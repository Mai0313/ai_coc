"""`ai_coc dataset scout`: opponent after opponent kept as a frame, none of them attacked."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, get_args
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

from ai_coc import commands, logging_setup
from ai_coc.ui import scouting
from ai_coc.models import (
    RunLog,
    LootOffer,
    ScoutKept,
    ScoutView,
    AdbEndpoint,
    ScoutReport,
    ScoutOptions,
    ScoutOutcome,
    VillageStock,
    DisplayTarget,
    LootThresholds,
)
from ai_coc.ui.attack import END_BATTLE, FIND_MATCH, ARMY_ATTACK, NEXT_TARGET, UNREADABLE_OPPONENTS
from ai_coc.ui.runner import SessionTakenError
from ai_coc.ui.scouting import WRITE_FAILURES, ScoutCollector
from ai_coc.adapters.adb import AdbController

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

PREFIX = "2026-11-29-120000-scout"


def _opponent(n: int, can_skip: bool = True) -> tuple[ScoutView, bytes]:
    """An opponent offering `n` of each resource, and its frame."""
    return ScoutView(
        loot=LootOffer(gold=n, elixir=n, dark=n), can_skip=can_skip
    ), f"frame {n}".encode()


def _collector(
    folder: Path, count: int = 10, keep_gold: int = 0, **rest: object
) -> ScoutCollector:
    return ScoutCollector(
        adb=AdbController(endpoint=AdbEndpoint(port=16384)),
        display=DisplayTarget(logical_id="1", physical_id="2"),
        thresholds=LootThresholds(),
        folder=folder,
        prefix=PREFIX,
        count=count,
        keep_gold=keep_gold,
        **rest,
    )


def _collect(
    collector: ScoutCollector,
    scouted: list[object] | Callable[..., object],
    golds: list[int | VillageStock | None],
    opened: Callable[[], bytes | None] | list[object] | None = None,
    home: bool = True,
) -> tuple[ScoutReport, list[tuple[int, int]], MagicMock, MagicMock]:
    """Run `collect` against canned opponents and gold readings: the report, the taps, the battle wait and `back`.

    `golds` is what `read_stock` reads, in order: the village before each
    search, then each new opponent's frame. `home` is whether leaving a
    search brings the village back; 結束戰鬥 is among the taps either way.
    """
    taps: list[tuple[int, int]] = []
    stocks = [
        VillageStock(gold=gold, elixir=0, dark=0) if isinstance(gold, int) else gold
        for gold in golds
    ]

    def leave() -> bool:
        taps.append(END_BATTLE)
        return home

    with (
        patch.object(
            ScoutCollector,
            "_open_attack_menu",
            **({"side_effect": opened} if opened else {"return_value": b"home"}),
        ),
        patch.object(ScoutCollector, "_tap", side_effect=taps.append),
        patch.object(ScoutCollector, "_scout", side_effect=scouted),
        patch.object(ScoutCollector, "_end_search", side_effect=leave),
        patch.object(ScoutCollector, "_give_up_search", return_value=home),
        patch.object(ScoutCollector, "_wait_out_battle", return_value=False) as waited,
        patch.object(scouting, "read_stock", side_effect=stocks),
        patch.object(scouting.time, "sleep"),
        patch.object(AdbController, "back") as back,
    ):
        report = collector.collect()
    return report, taps, waited, back


def test_each_opponent_is_kept_under_the_runs_name_until_the_count(tmp_path: Path) -> None:
    folder = tmp_path / "scout"
    report, taps, waited, _ = _collect(
        _collector(folder, count=3),
        [_opponent(1), _opponent(2), _opponent(3)],
        [100_000, 98_200, 96_400, 94_600],
    )
    assert (report.outcome, report.saved, report.folder) == ("collected", 3, folder)
    assert (report.gold_before, report.gold_after) == (100_000, 94_600)
    kept = sorted(folder.iterdir())
    assert [path.name for path in kept] == [f"{PREFIX}-000{n}.png" for n in (1, 2, 3)]
    assert [path.read_bytes() for path in kept] == [b"frame 1", b"frame 2", b"frame 3"]
    # Nothing is ever deployed: the search, a 下一個 between opponents, and out.
    assert taps == [FIND_MATCH, ARMY_ATTACK, NEXT_TARGET, NEXT_TARGET, END_BATTLE]
    waited.assert_not_called()


def test_a_game_gone_from_the_army_screen_is_not_tapped(tmp_path: Path) -> None:
    """Nothing reads that screen before its 攻擊."""
    with patch.object(AdbController, "in_front", return_value=False):
        report, taps, _, _ = _collect(_collector(tmp_path / "scout"), [], [100_000])
    assert (report.outcome, taps) == ("game_left", [FIND_MATCH])


def test_every_kept_frame_gets_a_journal_line_naming_it_and_the_loot(tmp_path: Path) -> None:
    """What a dataset built later reads instead of `logs/`."""
    run = RunLog(directory=tmp_path / "run")
    root = logging.getLogger()
    journal, level = logging_setup.Journal(run), root.level
    root.addHandler(journal)
    root.setLevel(logging.INFO)
    try:
        _collect(
            _collector(tmp_path / "scout", count=2), [_opponent(1), _opponent(2)], [9, 8, None]
        )
    finally:
        root.removeHandler(journal)
        root.setLevel(level)
    lines = [
        json.loads(line) for line in logging_setup.JOURNAL_PATH.read_text("utf-8").splitlines()
    ]
    kept = [ScoutKept.model_validate(line) for line in lines if line["event"] == "scout"]
    assert [(one.frame.name, one.loot.gold, one.gold) for one in kept] == [
        (f"{PREFIX}-0001.png", 1, 8),
        (f"{PREFIX}-0002.png", 2, None),
    ]
    assert kept[0].frame == tmp_path / "scout" / f"{PREFIX}-0001.png"


def test_an_opponent_a_missed_tap_left_up_is_kept_once_and_costs_no_fee(tmp_path: Path) -> None:
    report, taps, _, _ = _collect(
        _collector(tmp_path / "scout", count=2),
        [_opponent(1), _opponent(1), _opponent(2)],
        [10_000, 8_200, 6_400],
    )
    assert (report.outcome, report.saved, report.gold_after) == ("collected", 2, 6_400)
    assert taps == [FIND_MATCH, ARMY_ATTACK, NEXT_TARGET, NEXT_TARGET, END_BATTLE]


def test_no_search_is_paid_for_that_could_take_the_gold_under_the_floor(tmp_path: Path) -> None:
    """A search is judged with room for its press and every opponent `_scout` may skip on its own.

    The fee is the 1 800 the first search took, so each search may cost six of
    them: 98 200 leaves 87 400 and goes on, 96 400 would leave 85 600.
    """
    assert 1 + UNREADABLE_OPPONENTS == 6
    report, taps, _, _ = _collect(
        _collector(tmp_path / "scout", keep_gold=87_000),
        [_opponent(1), _opponent(2)],
        [100_000, 98_200, 96_400],
    )
    assert (report.outcome, report.saved) == ("gold_floor", 2)
    assert taps == [FIND_MATCH, ARMY_ATTACK, NEXT_TARGET, END_BATTLE]


def test_a_village_already_at_the_floor_searches_nothing(tmp_path: Path) -> None:
    report, taps, _, back = _collect(
        _collector(tmp_path / "scout", keep_gold=20_000), [], [10_000]
    )
    assert (report.outcome, report.saved, taps) == ("gold_floor", 0, [])
    back.assert_called_once()


def test_a_frame_whose_gold_will_not_read_is_taken_to_have_paid_the_last_fee(
    tmp_path: Path,
) -> None:
    report, _, _, _ = _collect(
        _collector(tmp_path / "scout", keep_gold=86_000),
        [_opponent(1), _opponent(2)],
        [100_000, 98_200, None],
    )
    assert (report.outcome, report.saved, report.gold_after) == ("gold_floor", 2, 96_400)


def test_the_fees_scout_paid_on_its_own_are_counted(tmp_path: Path) -> None:
    """An opponent skipped for unreadable loot cost a fee too: 3 600 over two searches is 1 800 each."""
    collector = _collector(tmp_path / "scout", count=3)
    opponents = iter((_opponent(1), _opponent(2), _opponent(3)))

    def scouted(*_args: object, **_kwargs: object) -> object:
        view = next(opponents)
        if view[0].loot.gold == 2:
            collector._swapped += 1
        return view

    report, _, _, _ = _collect(collector, scouted, [100_000, 98_200, 94_600, None])
    assert (report.outcome, report.gold_after) == ("collected", 92_800)


def test_a_frame_whose_bars_are_still_counting_up_is_not_believed(tmp_path: Path) -> None:
    """The run of 2026-11-30 that reported 2 897 萬 → 2 701 萬 while the village held 28 969 400.

    Its last frame caught the bars at 93.2% of the village's, gold, elixir and
    dark alike, and no search spends elixir or dark.
    """
    folder = tmp_path / "scout"

    def held(gold: int, elixir: int = 31_000_000, dark: int = 500_000) -> VillageStock:
        return VillageStock(gold=gold, elixir=elixir, dark=dark)

    report, _, _, _ = _collect(
        _collector(folder, count=3),
        [_opponent(1), _opponent(2), _opponent(3)],
        [
            held(28_974_800),
            held(28_973_000),
            held(28_971_200),
            held(27_012_361, 28_905_783, 466_222),
        ],
    )
    assert (report.outcome, report.gold_before, report.gold_after) == (
        "collected",
        28_974_800,
        28_969_400,
    )


def test_a_run_that_cannot_get_the_village_back_says_so(tmp_path: Path) -> None:
    """A scout screen left up starts a battle when its countdown ends."""
    report, taps, _, _ = _collect(
        _collector(tmp_path / "scout", count=1), [_opponent(1)], [10_000, 8_200], home=False
    )
    assert (report.outcome, report.stranded) == ("collected", True)
    assert taps[-1] == END_BATTLE
    assert commands.scout_text(report).splitlines()[-2].startswith("離開搜尋後沒等到村莊")


def test_a_search_given_up_on_without_the_village_back_searches_no_more(tmp_path: Path) -> None:
    report, taps, _, _ = _collect(
        _collector(tmp_path / "scout"), [None] * scouting.SEARCH_MISSES, [10_000] * 3, home=False
    )
    assert (report.outcome, report.stranded) == ("no_opponent", True)
    assert taps.count(FIND_MATCH) == 1


def test_a_floor_whose_gold_never_read_is_not_gambled_on(tmp_path: Path) -> None:
    report, taps, _, _ = _collect(_collector(tmp_path / "scout", keep_gold=1), [], [None])
    assert (report.outcome, taps) == ("gold_unread", [])


def test_a_frame_whose_gold_will_not_read_before_any_fee_was_seen_ends_a_floor(
    tmp_path: Path,
) -> None:
    """With no fee known, what that search took is not known either."""
    report, taps, _, _ = _collect(
        _collector(tmp_path / "scout", keep_gold=9_000), [_opponent(1)], [10_000, None]
    )
    assert (report.outcome, report.saved, report.gold_after) == ("gold_unread", 1, None)
    assert taps == [FIND_MATCH, ARMY_ATTACK, END_BATTLE]


def test_a_countdown_that_ran_out_is_waited_out_with_nothing_deployed(tmp_path: Path) -> None:
    forced = _opponent(1, can_skip=False)
    report, taps, waited, _ = _collect(
        _collector(tmp_path / "scout", count=2),
        [forced, _opponent(2)],
        [10_000, 8_200, 8_200, 6_400],
    )
    assert (report.outcome, report.saved, report.forced) == ("collected", 2, 1)
    waited.assert_called_once_with(forced[0].loot)
    assert taps == [FIND_MATCH, ARMY_ATTACK, FIND_MATCH, ARMY_ATTACK, END_BATTLE]


def test_a_forced_battle_on_the_last_frame_asked_for_searches_no_more(tmp_path: Path) -> None:
    report, taps, waited, _ = _collect(
        _collector(tmp_path / "scout", count=1), [_opponent(1, can_skip=False)], [10_000, 8_200]
    )
    assert (report.outcome, report.saved, report.forced) == ("collected", 1, 1)
    waited.assert_called_once()
    assert taps == [FIND_MATCH, ARMY_ATTACK]


def test_a_frame_that_will_not_write_is_said_and_the_run_goes_on(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    real = Path.write_bytes
    failed = iter((True, False, False))

    def write(path: Path, data: bytes) -> int:
        if next(failed):
            raise OSError("disk full")
        return real(path, data)

    with patch.object(Path, "write_bytes", write):
        report, _, _, _ = _collect(
            _collector(tmp_path / "scout", count=2),
            [_opponent(1), _opponent(2), _opponent(3)],
            [10_000, 8_200, 6_400, 4_600],
        )
    assert (report.outcome, report.saved, report.unwritten) == ("collected", 2, 1)
    assert "would not write" in caplog.text


def test_a_folder_that_takes_no_frame_stops_paying_for_searches(tmp_path: Path) -> None:
    taken = tmp_path / "taken"
    taken.write_bytes(b"")
    report, taps, _, _ = _collect(
        _collector(taken / "scout"),
        [_opponent(n) for n in range(1, WRITE_FAILURES + 1)],
        [10_000, *range(9_000, 9_000 - WRITE_FAILURES, -1)],
    )
    assert (report.outcome, report.saved, report.unwritten) == ("unwritable", 0, WRITE_FAILURES)
    assert taps[-1] == END_BATTLE
    assert taps.count(NEXT_TARGET) == WRITE_FAILURES - 1


def test_a_stop_between_opponents_leaves_the_search(tmp_path: Path) -> None:
    asked = iter((False, True))
    report, taps, _, _ = _collect(
        _collector(tmp_path / "scout", should_stop=lambda: next(asked)), [_opponent(1)], [9, 8]
    )
    assert (report.outcome, report.saved) == ("stopped", 1)
    assert taps[-1] == END_BATTLE


def test_another_devices_login_ends_the_run_with_its_frames_counted(tmp_path: Path) -> None:
    menus = iter((b"home",))

    def opened() -> bytes:
        try:
            return next(menus)
        except StopIteration:
            raise SessionTakenError from None

    report, _, _, _ = _collect(
        _collector(tmp_path / "scout", count=2),
        [_opponent(1, can_skip=False)],
        [10_000, 8_200],
        opened=opened,
    )
    assert (report.outcome, report.saved) == ("session_taken", 1)


def test_the_builder_base_is_named_and_left_alone(tmp_path: Path) -> None:
    collector = _collector(tmp_path / "scout")

    def elsewhere() -> None:
        collector._stuck = "other_village"

    report, taps, _, _ = _collect(collector, [], [], opened=elsewhere)
    assert (report.outcome, taps) == ("on_night", [])


def test_searches_that_find_nobody_end_the_run_after_a_few(tmp_path: Path) -> None:
    report, _, _, _ = _collect(
        _collector(tmp_path / "scout"), [None] * scouting.SEARCH_MISSES, [10_000] * 3
    )
    assert (report.outcome, report.saved) == ("no_opponent", 0)


def test_a_search_that_kept_frames_before_it_ran_dry_starts_the_count_again(
    tmp_path: Path,
) -> None:
    """Three such timeouts spread over a long batch are not three searches that found nobody."""
    kept_then_dry = [_opponent(1), None, _opponent(2), None, _opponent(3), None]
    report, taps, _, _ = _collect(
        _collector(tmp_path / "scout"),
        [*kept_then_dry, *[None] * scouting.SEARCH_MISSES],
        [10_000] * 9,
    )
    assert (report.outcome, report.saved) == ("no_opponent", 3)
    assert taps.count(FIND_MATCH) == 3 + scouting.SEARCH_MISSES


def test_every_outcome_has_a_line_of_its_own() -> None:
    assert set(commands.SCOUT_LINES) == set(get_args(ScoutOutcome))
    lines = list(commands.SCOUT_LINES.values())
    assert len(set(lines)) == len(lines)


def test_the_answer_says_what_was_kept_where_and_the_gold_it_took(tmp_path: Path) -> None:
    text = commands.scout_text(
        ScoutReport(
            outcome="gold_floor",
            folder=tmp_path,
            saved=12,
            gold_before=3_000_000,
            gold_after=2_978_400,
            forced=1,
            unwritten=2,
        )
    )
    first, gold, forced, unwritten, why = text.splitlines()
    assert first == f"存了 12 張偵察畫面到 {tmp_path}"
    assert "-" in gold
    assert "1 場" in forced
    assert "2 張" in unwritten
    assert why == commands.SCOUT_LINES["gold_floor"]


def test_the_command_hands_the_collector_its_folder_and_the_runs_name(tmp_path: Path) -> None:
    run = RunLog(directory=tmp_path / PREFIX)
    with (
        patch.object(commands, "_controller"),
        patch.object(commands, "_settle_game"),
        patch.object(commands, "ScoutCollector") as built,
    ):
        commands.scout(ScoutOptions(folder=tmp_path / "mine", count=5, keep_gold=7), run.frames)
    made = built.call_args.kwargs
    assert (made["folder"], made["prefix"], made["count"], made["keep_gold"]) == (
        tmp_path / "mine",
        PREFIX,
        5,
        7,
    )
