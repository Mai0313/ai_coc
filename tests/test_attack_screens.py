"""`ai_coc attack --screens`: keep pre-drop day and night battle screens alongside `worlds.tsv`."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Self
import logging
from pathlib import Path
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from ai_coc import plans, commands, logging_setup
from ai_coc.ui import attack
from ai_coc.models import (
    RunLog,
    FrameLog,
    AppConfig,
    AttackRun,
    LootOffer,
    ScreenKept,
    AdbEndpoint,
    AttackReport,
    AttackSeries,
    VillageStock,
    AttackOptions,
    DisplayTarget,
    LootThresholds,
    ScreensSummary,
)
from ai_coc.ui.attack import DEPLOY_LINES, OPENING_FRAME, AttackRunner
from ai_coc.ui.scouting import ScoutCollector
from ai_coc.adapters.adb import AdbController

if TYPE_CHECKING:
    import pytest

PREFIX = "2026-12-03-010000-attack"
DISPLAY = DisplayTarget(logical_id="1", physical_id="2")


def _adb(frames: FrameLog | None = None) -> AdbController:
    return AdbController(endpoint=AdbEndpoint(port=16384), frames=frames)


def _runner(
    *,
    world: str = "day",
    screens: Path | None = None,
    screen_prefix: str = PREFIX,
    frames: FrameLog | None = None,
) -> AttackRunner:
    return AttackRunner(
        adb=_adb(frames),
        display=DISPLAY,
        world=world,  # type: ignore[arg-type]
        thresholds=LootThresholds(),
        screens=screens,
        screen_prefix=screen_prefix,
    )


def _run_day_deploy(
    runner: AttackRunner,
    *,
    zoomed: bytes = b"day-zoomed",
    centred: bytes = b"day-centred",
    groups: list[list[int]] | None = None,
) -> MagicMock:
    """Drive `AttackRunner._deploy` with distinct frames at each camera stage."""
    cards = [[171], [557]] if groups is None else groups
    with (
        patch.object(runner, "_settle_zoom", return_value=zoomed),
        patch.object(runner, "_settle_camera", return_value=centred),
        patch.object(attack, "card_groups", return_value=cards),
        patch.object(attack, "counted_cards", return_value=[]),
        patch.object(attack, "freeze_cards", return_value=[]),
        patch.object(runner, "_plan", return_value=plans.default_day()),
        patch.object(runner, "_frame", return_value=b"day-battle"),
        patch.object(
            runner, "_flank", side_effect=lambda _shot, plan: (DEPLOY_LINES["top_left"], plan)
        ),
        patch.object(runner, "_play_tactic") as played,
    ):
        runner._deploy(b"day-raw")
    return played


def _run_night_deploy(
    runner: AttackRunner,
    *,
    stage: int,
    zoomed: bytes = b"night-zoomed",
    centred: bytes = b"night-centred",
    groups: list[list[int]] | None = None,
) -> tuple[list[int], list[int]] | None:
    """Drive `AttackRunner._deploy_night` with distinct zoomed vs camera-settled frames."""
    cards = [[164, 307]] if groups is None else groups
    with (
        patch.object(runner, "_settle_zoom", return_value=zoomed),
        patch.object(runner, "_settle_camera", return_value=centred),
        patch.object(attack, "card_groups", return_value=cards),
        patch.object(attack, "counted_cards", return_value=[307]),
        patch.object(attack, "live_cards", return_value=[164]),
        patch.object(runner, "_night_plan", return_value=plans.default_night()),
        patch.object(runner, "_flank", return_value=(DEPLOY_LINES["top_left"], None)),
        patch.object(runner, "_drop_singles", return_value=([164], [])),
        patch.object(runner, "_send_selected"),
        patch.object(runner, "_hold"),
        patch.object(runner, "_spread_night", return_value=[307]),
    ):
        return runner._deploy_night(b"night-raw", stage=stage)


def _with_journal(tmp_path: Path) -> tuple[logging_setup.Journal, int]:
    run = RunLog(directory=tmp_path / "run")
    root = logging.getLogger()
    journal, level = logging_setup.Journal(run), root.level
    root.addHandler(journal)
    root.setLevel(logging.INFO)
    return journal, level


def test_without_screens_nothing_is_written_and_opening_is_unchanged(tmp_path: Path) -> None:
    frames = FrameLog(directory=tmp_path / "run" / "frames")
    runner = _runner(world="day", screens=None, frames=frames)
    with (
        patch.object(runner, "_settle_zoom", return_value=b"zoomed"),
        patch.object(runner, "_settle_camera", return_value=b"centred"),
        patch.object(attack, "card_groups", return_value=[[171], [557]]),
        patch.object(attack, "counted_cards", return_value=[]),
        patch.object(attack, "freeze_cards", return_value=[]),
        patch.object(runner, "_plan", return_value=plans.default_day()),
        patch.object(runner, "_frame", return_value=b"battle"),
        patch.object(runner, "_clear_flank", return_value=b"flanked"),
        patch.object(attack, "read_field", return_value="no_model"),
        patch.object(runner, "_play_tactic"),
    ):
        runner._deploy(b"raw")
    assert runner.screens_summary() is None
    assert (frames.directory / f"{OPENING_FRAME}.png").read_bytes() == b"flanked"
    assert not (tmp_path / "worlds.tsv").exists()


def test_day_deploy_keeps_settled_camera_frame_writes_tsv_and_journal(tmp_path: Path) -> None:
    folder = tmp_path / "dataset"
    frames = FrameLog(directory=tmp_path / "run" / "frames")
    runner = _runner(world="day", screens=folder, frames=frames)
    journal, level = _with_journal(tmp_path)
    try:
        with (
            patch.object(runner, "_settle_zoom", return_value=b"day-zoomed"),
            patch.object(runner, "_settle_camera", return_value=b"day-centred"),
            patch.object(attack, "card_groups", return_value=[[171], [557]]),
            patch.object(attack, "counted_cards", return_value=[]),
            patch.object(attack, "freeze_cards", return_value=[]),
            patch.object(runner, "_plan", return_value=plans.default_day()),
            patch.object(runner, "_frame", return_value=b"day-battle"),
            patch.object(runner, "_clear_flank", return_value=b"day-after-flank"),
            patch.object(attack, "read_field", return_value="no_model"),
            patch.object(runner, "_play_tactic"),
        ):
            runner._deploy(b"day-raw")
    finally:
        logging.getLogger().removeHandler(journal)
        logging.getLogger().setLevel(level)

    expected = folder / f"{PREFIX}-0001.png"
    assert expected.read_bytes() == b"day-centred"
    # `opening.png` stays independent and keeps the post-flank frame.
    assert (frames.directory / f"{OPENING_FRAME}.png").read_bytes() == b"day-after-flank"
    tsv = (folder / "worlds.tsv").read_bytes()
    assert b"\r" not in tsv
    assert tsv == f"{PREFIX}-0001\tday\n".encode()
    assert sorted(p.name for p in folder.iterdir()) == [f"{PREFIX}-0001.png", "worlds.tsv"]

    summary = runner.screens_summary()
    assert summary == ScreensSummary(folder=folder, day=1, night=0, unwritten=0)
    assert summary is not None
    assert summary.saved == 1

    lines = [
        json.loads(line) for line in logging_setup.JOURNAL_PATH.read_text("utf-8").splitlines()
    ]
    kept = [ScreenKept.model_validate(line) for line in lines if line["event"] == "screen"]
    assert kept == [ScreenKept(frame=expected, world="day", stage=None)]


def test_empty_card_row_keeps_nothing_and_creates_no_folder(tmp_path: Path) -> None:
    folder = tmp_path / "unused"
    day_runner = _runner(world="day", screens=folder)
    _run_day_deploy(day_runner, groups=[])
    assert day_runner.screens_summary() == ScreensSummary(folder=folder)
    assert not folder.exists()

    night_runner = _runner(world="night", screens=folder)
    assert _run_night_deploy(night_runner, stage=0, groups=[]) is None
    assert night_runner.screens_summary() == ScreensSummary(folder=folder)
    assert not folder.exists()


def test_night_row_with_no_troops_keeps_nothing_and_writes_no_tsv(tmp_path: Path) -> None:
    """A non-battle screen that slips past `card_groups` with no troop counts must not be saved."""
    folder = tmp_path / "no_troops"
    runner = _runner(world="night", screens=folder)
    with (
        patch.object(runner, "_settle_zoom", return_value=b"night-zoomed"),
        patch.object(runner, "_settle_camera", return_value=b"night-centred"),
        patch.object(attack, "card_groups", return_value=[[164]]),
        patch.object(attack, "counted_cards", return_value=[]),
        patch.object(attack, "live_cards", return_value=[164]),
    ):
        assert runner._deploy_night(b"night-raw", stage=0) is None
    assert runner.screens_summary() == ScreensSummary(folder=folder, day=0, night=0, unwritten=0)
    assert not folder.exists()
    assert not (folder / "worlds.tsv").exists()


def test_night_stage_one_keeps_centred_and_stage_two_keeps_zoomed_before_drag(
    tmp_path: Path,
) -> None:
    """Stage 2 opens with a preselected machine that `_settle_camera`'s drag can deploy."""
    folder = tmp_path / "night_screens"
    runner = _runner(world="night", screens=folder)
    journal, level = _with_journal(tmp_path)
    try:
        assert (
            _run_night_deploy(runner, stage=0, zoomed=b"s1-zoomed", centred=b"s1-centred")
            is not None
        )
        assert (
            _run_night_deploy(
                runner, stage=1, zoomed=b"s2-zoomed-clean", centred=b"s2-after-camera-drag"
            )
            is not None
        )
    finally:
        logging.getLogger().removeHandler(journal)
        logging.getLogger().setLevel(level)

    first = folder / f"{PREFIX}-0001.png"
    second = folder / f"{PREFIX}-0002.png"
    assert first.read_bytes() == b"s1-centred"
    assert second.read_bytes() == b"s2-zoomed-clean"
    assert (folder / "worlds.tsv").read_bytes() == (
        f"{PREFIX}-0001\tnight\n{PREFIX}-0002\tnight\n".encode()
    )

    summary = runner.screens_summary()
    assert summary == ScreensSummary(folder=folder, day=0, night=2, unwritten=0)
    assert summary is not None
    assert summary.saved == 2

    lines = [
        json.loads(line) for line in logging_setup.JOURNAL_PATH.read_text("utf-8").splitlines()
    ]
    kept = [ScreenKept.model_validate(line) for line in lines if line["event"] == "screen"]
    assert kept == [
        ScreenKept(frame=first, world="night", stage=1),
        ScreenKept(frame=second, world="night", stage=2),
    ]


def test_never_overwrites_existing_png_or_duplicates_worlds_tsv_stem(tmp_path: Path) -> None:
    folder = tmp_path / "shared"
    folder.mkdir()
    # Seq 1 exists as a PNG on disk; seq 2 exists only in `worlds.tsv` (and lacks a trailing LF).
    existing_png = folder / f"{PREFIX}-0001.png"
    existing_png.write_bytes(b"precious-existing")
    tsv_path = folder / "worlds.tsv"
    tsv_path.write_bytes(f"{PREFIX}-0002\tday".encode())

    runner = _runner(world="night", screens=folder)
    assert _run_night_deploy(runner, stage=0, centred=b"new-night") is not None

    assert existing_png.read_bytes() == b"precious-existing"
    assert not (folder / f"{PREFIX}-0002.png").exists()
    written = folder / f"{PREFIX}-0003.png"
    assert written.read_bytes() == b"new-night"
    assert tsv_path.read_bytes() == f"{PREFIX}-0002\tday\n{PREFIX}-0003\tnight\n".encode()
    assert runner.screens_summary() == ScreensSummary(folder=folder, day=0, night=1, unwritten=0)


def test_folder_as_file_does_not_interrupt_attack(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "not_a_dir"
    blocker.write_bytes(b"file")
    runner = _runner(world="day", screens=blocker)
    with caplog.at_level(logging.WARNING):
        played = _run_day_deploy(runner)
    played.assert_called_once()
    assert runner.screens_summary() == ScreensSummary(folder=blocker, day=0, night=0, unwritten=1)
    assert any("not writable" in record.getMessage() for record in caplog.records)


def test_png_write_error_cleans_up_partial_file_and_continues_attack(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "broken_png"
    runner = _runner(world="day", screens=folder)
    real_open = Path.open

    class FailingWriter:
        def __init__(self, inner: object) -> None:
            self._inner = inner

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            self._inner.close()  # type: ignore[attr-defined]

        def write(self, _data: bytes) -> int:
            raise OSError("disk full")

    def open_failing(path: Path, mode: str = "r", *args: object, **kwargs: object) -> object:
        handle = real_open(path, mode, *args, **kwargs)
        if mode == "xb":
            return FailingWriter(handle)
        return handle

    with patch.object(Path, "open", open_failing), caplog.at_level(logging.WARNING):
        played = _run_day_deploy(runner)

    played.assert_called_once()
    assert list(folder.iterdir()) == []
    assert runner.screens_summary() == ScreensSummary(folder=folder, day=0, night=0, unwritten=1)
    assert any("would not write" in record.getMessage() for record in caplog.records)


def test_worlds_tsv_write_error_rolls_back_png_to_prevent_orphan(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A night PNG left without its `worlds.tsv` row would be misclassified as day by coc-vision."""
    folder = tmp_path / "rollback"
    runner = _runner(world="night", screens=folder)
    with (
        patch.object(attack, "_append_world_entry", side_effect=OSError("readonly tsv")),
        caplog.at_level(logging.WARNING),
    ):
        result = _run_night_deploy(runner, stage=0, centred=b"night-frame")

    assert result is not None
    assert list(folder.iterdir()) == []
    assert runner.screens_summary() == ScreensSummary(folder=folder, day=0, night=0, unwritten=1)
    assert any("removed" in record.getMessage() for record in caplog.records)


def test_bounded_sequence_probing_stops_without_hanging(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "full_seq"
    folder.mkdir()
    for seq in (1, 2, 3):
        (folder / f"{PREFIX}-{seq:04d}.png").write_bytes(b"taken")
    runner = _runner(world="day", screens=folder)
    with patch.object(attack, "SCREEN_SEQ_ATTEMPTS", 3), caplog.at_level(logging.WARNING):
        played = _run_day_deploy(runner)
    played.assert_called_once()
    assert not (folder / "worlds.tsv").exists()
    assert runner.screens_summary() == ScreensSummary(folder=folder, day=0, night=0, unwritten=1)
    assert any("No free attack screen name" in record.getMessage() for record in caplog.records)


def test_commands_attack_wires_screens_and_reports_zero_when_stopped_early(tmp_path: Path) -> None:
    folder = tmp_path / "out_screens"
    frames = FrameLog(directory=tmp_path / PREFIX / "frames")
    real_runner = _runner(world="day", screens=folder, screen_prefix=PREFIX)

    with (
        patch.object(commands, "_controller", return_value=_adb(frames)),
        patch.object(commands.ConfigStore, "load", return_value=AppConfig()),
        patch.object(commands, "_planner", return_value=None),
        patch.object(commands, "_settle_game", return_value=DISPLAY),
        patch.object(commands, "AttackRunner", return_value=real_runner) as built,
    ):
        run = commands.attack(
            AttackOptions(rounds=1, screens=folder), frames, should_stop=lambda: True
        )

    assert built.call_args.kwargs["screens"] == folder
    assert built.call_args.kwargs["screen_prefix"] == PREFIX
    assert run.ending == "stopped"
    assert run.screens == ScreensSummary(folder=folder, day=0, night=0, unwritten=0)


def _attack_folder(tmp_path: Path, config: AppConfig, options: AttackOptions) -> Path | None:
    frames = FrameLog(directory=tmp_path / PREFIX / "frames")
    with (
        patch.object(commands, "_controller", return_value=_adb(frames)),
        patch.object(commands.ConfigStore, "load", return_value=config),
        patch.object(commands, "_planner", return_value=None),
        patch.object(commands, "_settle_game", return_value=DISPLAY),
        patch.object(commands, "AttackRunner", return_value=_runner()) as built,
    ):
        commands.attack(options, frames, should_stop=lambda: True)
    return built.call_args.kwargs["screens"]


def test_the_setting_keeps_screens_in_todays_farming_folder(tmp_path: Path) -> None:
    base = tmp_path / "dataset"
    folder = _attack_folder(tmp_path, AppConfig(battle_screens=base), AttackOptions(rounds=1))
    assert folder == base / f"{datetime.now():%Y%m%d}_attack_farming"


def test_screens_flag_overrides_the_setting_as_given(tmp_path: Path) -> None:
    given = tmp_path / "given"
    config = AppConfig(battle_screens=tmp_path / "dataset")
    assert _attack_folder(tmp_path, config, AttackOptions(rounds=1, screens=given)) == given


def test_screen_prefix_falls_back_when_none_is_configured(tmp_path: Path) -> None:
    folder = tmp_path / "fallback_prefix"
    runner = _runner(world="day", screens=folder, screen_prefix="")
    _run_day_deploy(runner, centred=b"day-fallback")
    assert (folder / "attack-0001.png").read_bytes() == b"day-fallback"
    assert (folder / "worlds.tsv").read_bytes() == b"attack-0001\tday\n"


def test_commands_attack_without_screens_returns_none_summary(tmp_path: Path) -> None:
    frames = FrameLog(directory=tmp_path / PREFIX / "frames")
    mock_runner = MagicMock(name="AttackRunner")
    with (
        patch.object(commands, "_controller", return_value=_adb(frames)),
        patch.object(commands.ConfigStore, "load", return_value=AppConfig()),
        patch.object(commands, "_planner", return_value=None),
        patch.object(commands, "_settle_game", return_value=DISPLAY),
        patch.object(commands, "AttackRunner", return_value=mock_runner) as built,
    ):
        run = commands.attack(AttackOptions(rounds=1), frames, should_stop=lambda: True)
    assert built.call_args.kwargs["screens"] is None
    assert run.screens is None


def test_attack_text_formats_screens_for_both_village_and_no_village(tmp_path: Path) -> None:
    folder = tmp_path / "screens"
    base_no_village = commands.attack_text(AttackRun(ending="stopped"))
    assert "開局畫面" not in base_no_village

    no_village = commands.attack_text(
        AttackRun(ending="stopped", screens=ScreensSummary(folder=folder, day=0, night=0))
    )
    assert no_village.splitlines() == [
        base_no_village,
        f"存了 0 張開局畫面 (日 0, 夜 0) 到 {folder}",
    ]

    played = AttackSeries([
        AttackReport(
            world="day",
            outcome="took_loot",
            attacked=LootOffer(gold=1, elixir=1, dark=1),
            holding=VillageStock(gold=100, elixir=100, dark=10),
        )
    ])
    without_screens = commands.attack_text(AttackRun(ending="repeat_done", rounds=played))
    assert "開局畫面" not in without_screens

    with_screens = commands.attack_text(
        AttackRun(
            ending="repeat_done",
            rounds=played,
            screens=ScreensSummary(folder=folder, day=2, night=1, unwritten=1),
        )
    )
    assert with_screens.startswith(without_screens + "\n")
    assert with_screens.splitlines()[-2:] == [
        f"存了 3 張開局畫面 (日 2, 夜 1) 到 {folder}",
        "有 1 張沒寫進去",
    ]


def test_old_runs_jsonl_and_screen_events_stay_compatible_with_journal_readers(
    tmp_path: Path,
) -> None:
    # Old AttackRun payload without `screens` still parses with `screens is None`.
    legacy_run = AttackRun.model_validate_json('{"ending": "repeat_done", "rounds": []}')
    assert legacy_run.screens is None

    start = datetime.fromisoformat("2026-12-03T01:00:00+08:00")
    report = AttackReport(
        world="day",
        outcome="took_loot",
        attacked=LootOffer(gold=500_000, elixir=500_000, dark=5_000),
        holding=VillageStock(gold=1_000_000, elixir=1_000_000, dark=10_000),
    )
    second_report = report.model_copy(
        update={"holding": VillageStock(gold=1_500_000, elixir=1_400_000, dark=15_000)}
    )
    run_dir = tmp_path / "logs" / PREFIX
    run_dir.mkdir(parents=True)
    lines = [
        {
            "run": PREFIX,
            "at": start.isoformat(),
            "event": "start",
            "command": "attack",
            "log": str(run_dir),
            "caller": {"agent": "codex", "session": "s1-farm", "mission": "farm"},
            "pid": 999999,
        },
        {
            "run": PREFIX,
            "at": (start + timedelta(seconds=10)).isoformat(),
            "event": "screen",
            "frame": str(tmp_path / "screens" / f"{PREFIX}-0001.png"),
            "world": "day",
            "stage": None,
        },
        {
            "run": PREFIX,
            "at": (start + timedelta(minutes=1)).isoformat(),
            "event": "round",
            "round": 1,
            "report": report.model_dump(mode="json"),
            "holding": report.holding.model_dump(mode="json") if report.holding else None,
        },
        {
            "run": PREFIX,
            "at": (start + timedelta(minutes=2)).isoformat(),
            "event": "round",
            "round": 2,
            "report": second_report.model_dump(mode="json"),
            "holding": second_report.holding.model_dump(mode="json")
            if second_report.holding
            else None,
        },
        {
            "run": PREFIX,
            "at": (start + timedelta(minutes=3)).isoformat(),
            "event": "end",
            "exit": 0,
            "outcome": "repeat_done",
            "result": {"ending": "repeat_done", "rounds": []},
        },
    ]
    logging_setup.JOURNAL_PATH.write_text(
        "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8"
    )

    farmed = commands.farmed_runs(by="s1")
    assert len(farmed.villages) == 1
    assert farmed.villages[0].battles == 2
    assert farmed.villages[0].gained == VillageStock(gold=500_000, elixir=400_000, dark=5_000)

    tended = commands.tended(by="s1")
    assert tended.upgrades == []
    assert tended.lost == []

    turnaround = commands.turnaround()
    assert turnaround.samples == []

    waited = commands.wait(Path(PREFIX))
    assert waited.outcome == "finished"
    assert waited.run_outcome == "repeat_done"


def test_scout_collector_is_unaffected_by_attack_runner_screen_fields(tmp_path: Path) -> None:
    folder = tmp_path / "scout"
    collector = ScoutCollector(
        adb=_adb(),
        display=DISPLAY,
        thresholds=LootThresholds(),
        folder=folder,
        prefix="2026-12-03-010000-scout",
        count=1,
    )
    assert collector.screens is None
    assert collector.screens_summary() is None
