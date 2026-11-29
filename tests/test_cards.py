"""`ai_coc dataset cards`: every unit card the profile window shows, cut out and named.

The two frames are the ones checked tile by tile with the user on 2026-11-29: the 我的個人資料 tab after one swipe (部隊 and 英雄 whole) and at the bottom of the scroll. Neither shows a name or a clan.
"""

from __future__ import annotations

import io
import json
from typing import get_args
from pathlib import Path
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

from PIL import Image
import pytest

from ai_coc import commands
from ai_coc.models import (
    RunLog,
    CardTile,
    CardUnit,
    CardPanel,
    ExportRow,
    GameLevel,
    GameEntity,
    CardsReport,
    CardsOptions,
    CardsOutcome,
    ExportReport,
    GameEntities,
    DisplayTarget,
    VillageExport,
)
from ai_coc.parsers import profile

FRAMES = Path(__file__).parent / "frames"
TOP = (FRAMES / "profile_cards_top.png").read_bytes()
BOTTOM = (FRAMES / "profile_cards_bottom.png").read_bytes()
DISPLAY = DisplayTarget(logical_id="0", physical_id="0")

# What each section's badges say on the two frames, in the tab's order, None
# for a locked card: the levels the village export of that day gave them.
LEVELS: dict[str, list[int | None]] = {
    "heroes": [81, 83, 100, 90, 60, 30],
    "units": [
        *(13, 14, 4, 3, 9, 14, 14, 2, 14, 8),
        *(13, 8, 9, 8, 7, 5, 4, 4, 3, 14),
        *(13, 12, 1, 2, 8, 10, 9, 4, 4, 7),
        *(4, 4, 1, 1, 1, 1, 3, 1, 1, 1),
        *(1, 1, 3, None),
    ],
    "pets": [3, 2, 3, 2, 2, 4, 5, 10, 8, 12, 10, 10],
    "guardians": [1, 1, 5],
    "spells": [5, 12, 7, 1, 8, 1, 4, 1, 5, 5, None, 13, 8, 7, 8, 1, 5, 6, 4],
    "siege_machines": [1, 1, 1, 1, 6, 1, 1, 4, 4],
}


def _whole(png: bytes) -> list[CardPanel]:
    return [panel for panel in profile.card_panels(png) if panel.whole]


def _sections() -> dict[str, tuple[bytes, CardPanel]]:
    """Each section where the two frames show it whole, picked by hand."""
    top, bottom = _whole(TOP), _whole(BOTTOM)
    left, right = ([p for p in bottom if p.column == side] for side in ("left", "right"))
    return {
        "heroes": (TOP, next(p for p in top if p.column == "left")),
        "units": (TOP, next(p for p in top if p.column == "right")),
        "pets": (BOTTOM, left[0]),
        "guardians": (BOTTOM, left[1]),
        "spells": (BOTTOM, right[0]),
        "siege_machines": (BOTTOM, right[1]),
    }


class TestTheTab:
    def test_the_profile_tab_on_home_reads_and_other_pages_do_not(self) -> None:
        for png in (TOP, BOTTOM):
            assert profile.profile_open(png)
            assert profile.home_open(png)
        settings = (FRAMES / "hud_settings.png").read_bytes()
        village = (FRAMES / "hud_day.png").read_bytes()
        for png in (settings, village):
            assert not profile.profile_open(png)
            assert not profile.home_open(png)

    def test_each_frame_shows_the_sections_the_scroll_put_whole_on_it(self) -> None:
        """After one swipe 英雄 and 部隊; at the bottom 戰寵, 守衛, 法術 and 攻城機器; the rest cut by the view."""
        shown = {
            png: [(p.column, p.whole, len(p.boxes)) for p in profile.card_panels(png)]
            for png in (TOP, BOTTOM)
        }
        assert shown[TOP] == [
            ("left", True, 6),
            ("left", False, 0),
            ("right", True, 44),
            ("right", False, 0),
        ]
        assert shown[BOTTOM] == [
            ("left", True, 12),
            ("left", True, 3),
            ("right", True, 19),
            ("right", True, 9),
        ]

    def test_every_card_is_cut_where_the_checked_cut_put_it(self) -> None:
        """The 93 boxes the user checked tile by tile: each section's row tops and column lefts, 64x64 each.

        The tenth troop of a row sits on the fractional pitch, not ten integer steps on.
        """
        checked = {
            "heroes": ([619], [201, 274, 348, 421, 495, 568]),
            "units": (
                [292, 373, 453, 535, 616],
                [683, 753, 824, 895, 966, 1036, 1107, 1178, 1248, 1319],
            ),
            "pets": ([333, 410], [201, 274, 348, 421, 495, 568]),
            "guardians": ([605], [201, 275, 348]),
            "spells": ([335, 407], [684, 755, 825, 896, 967, 1038, 1109, 1179, 1250, 1321]),
            "siege_machines": ([605], [681, 752, 822, 893, 963, 1033, 1104, 1174, 1245]),
        }
        for section, (_, panel) in _sections().items():
            tops, lefts = checked[section]
            boxes = [(x, y, x + 64, y + 64) for y in tops for x in lefts]
            assert panel.boxes == boxes[: len(LEVELS[section])], section

    def test_each_badge_reads_its_level_and_a_grey_card_reads_locked(self) -> None:
        for section, (png, panel) in _sections().items():
            reads = profile.read_cards(png, panel.boxes)
            assert [None if locked else level for locked, level in reads] == LEVELS[section], (
                section
            )
            assert all((level is None) == locked for locked, level in reads), section

    def test_badges_the_first_live_run_could_not_read_now_read(self) -> None:
        """Two cards of the live run of 2026-11-29: an 8 with a lone pixel of antialiasing on its top, and a gold badge whose rim curls into a tall patch."""
        # Single cards stay out of `tests/frames/` itself, which every reader sweeps as whole frames.
        for name, level in (("king_81.png", 81), ("warden_4.png", 4)):
            frame = Image.new("RGB", (1600, 900))
            with Image.open(FRAMES / "cards" / name) as card:
                frame.paste(card.convert("RGB"), (0, 0))
            picture = io.BytesIO()
            frame.save(picture, "PNG")
            assert profile.read_cards(picture.getvalue(), [(0, 0, 64, 64)]) == [(False, level)], (
                name
            )

    def test_a_part_filled_row_stays_in_its_section(self) -> None:
        """A short row's top border stands as a run of its own; it must not split the section in two."""
        image = Image.open(io.BytesIO(BOTTOM)).convert("RGB")
        # Paint the last three pets over with the panel's colour, as a village of nine would show.
        image.paste((95, 106, 140), (419, 404, 640, 482))
        picture = io.BytesIO()
        image.save(picture, "PNG")
        left = [p for p in _whole(picture.getvalue()) if p.column == "left"]
        assert [len(p.boxes) for p in left] == [9, 3]


class TestTheScroll:
    def test_two_frames_line_up_on_how_far_the_content_moved(self) -> None:
        assert profile.scroll_shift(TOP, BOTTOM) == 430
        assert profile.scroll_shift(BOTTOM, BOTTOM) == 0

    def test_a_frame_of_something_else_lines_up_with_nothing(self) -> None:
        assert profile.scroll_shift(TOP, (FRAMES / "hud_day.png").read_bytes()) is None


def _entity(data_id: int, en: str, table: str = "characters", **needs: int) -> GameEntity:
    return GameEntity(
        data_id=data_id,
        en=en,
        zh=f"{en}中",
        world="day",
        table=table,
        max_lvl=10,
        levels=[GameLevel(lvl=1, needs=needs)],
    )


def _export(**sections: list[tuple[int, int]]) -> VillageExport:
    return VillageExport(
        tag="#TEST",
        exported_at="2026-11-29 17:32",
        timestamp=0,
        day={
            name: [ExportRow(data=data, lvl=lvl, en=f"row {data}") for data, lvl in rows]
            for name, rows in sections.items()
        },
        night={},
    )


class TestTheNames:
    def test_units_go_by_the_hall_that_unlocks_them_then_its_level(self) -> None:
        """The giant, unlocked at barracks 3, before the goblin at 4, whatever their data_ids."""
        tables = GameEntities(
            game_version="1",
            reading=1,
            halls={},
            entities=[
                _entity(4, "Minion", dark_barracks=1),
                _entity(2, "Goblin", barracks=4),
                _entity(3, "Giant", barracks=3),
                _entity(9, "Barch Squad", squad_barracks=1),
                _entity(7, "Super Barbarian"),
                _entity(8, "Wall Wrecker", siege_workshop=1),
            ],
        )
        units = profile.card_units("units", _export(units=[(2, 5), (3, 6), (4, 7)]), tables)
        assert [(u.en, u.level) for u in units] == [
            ("Giant", 6),
            ("Goblin", 5),
            ("Minion", 7),
            ("Barch Squad", None),
        ]

    def test_a_second_copy_of_a_unit_the_village_has_is_no_unit(self) -> None:
        tables = GameEntities(
            game_version="1",
            reading=1,
            halls={},
            entities=[
                _entity(10, "Unicorn", "pets", pet_house=4),
                _entity(11, "Unicorn", "pets", pet_house=1),
                _entity(12, "Phoenix", "pets", pet_house=8),
                _entity(13, "Phoenix", "pets", pet_house=8),
            ],
        )
        units = profile.card_units("pets", _export(pets=[(10, 2)]), tables)
        assert [(u.data_id, u.level) for u in units] == [(10, 2), (12, None)]

    def test_guardians_and_a_village_without_tables_go_by_data_id(self) -> None:
        export = _export(guardians=[(107000008, 5), (107000000, 1)], units=[(3, 6), (2, 5)])
        assert [u.data_id for u in profile.card_units("guardians", export, None)] == [
            107000000,
            107000008,
        ]
        assert [u.data_id for u in profile.card_units("units", export, None)] == [2, 3]

    def test_a_card_whose_badge_reads_its_units_level_is_certain(self) -> None:
        units = [CardUnit(data_id=n, level=level) for n, level in enumerate((3, 5, None))]
        named = profile.name_cards([(False, 3), (False, 5), (True, None)], units)
        assert [(u.data_id if u else None, c) for u, c in named] == [
            (0, "certain"),
            (1, "certain"),
            (2, "unsure"),
        ]

    def test_an_unread_or_other_level_is_named_by_its_place_and_unsure(self) -> None:
        units = [CardUnit(data_id=n, level=level) for n, level in enumerate((3, 5, 7))]
        named = profile.name_cards([(False, 3), (False, None), (False, 8)], units)
        assert [(u.data_id if u else None, c) for u, c in named] == [
            (0, "certain"),
            (1, "unsure"),
            (2, "unsure"),
        ]

    def test_a_card_the_export_lacks_moves_no_name_but_its_own(self) -> None:
        """An extra card in the middle is `unknown`; its neighbours keep theirs."""
        units = [CardUnit(data_id=n, level=level) for n, level in enumerate((3, 5, 7))]
        named = profile.name_cards([(False, 3), (False, 9), (False, 5), (False, 7)], units)
        assert [(u.data_id if u else None, c) for u, c in named] == [
            (0, "certain"),
            (None, "unknown"),
            (1, "certain"),
            (2, "certain"),
        ]

    def test_a_locked_unit_the_tab_leaves_out_shifts_nothing(self) -> None:
        units = [CardUnit(data_id=n, level=level) for n, level in enumerate((3, None, 5))]
        named = profile.name_cards([(False, 3), (False, 5)], units)
        assert [(u.data_id if u else None, c) for u, c in named] == [
            (0, "certain"),
            (2, "certain"),
        ]


def _cards(
    tmp_path: Path, screens: list[bytes], **patches: object
) -> tuple[CardsReport, MagicMock]:
    """Run the command against canned screens: the report and the controller it drove."""
    run = RunLog(directory=tmp_path / "2026-11-29-180000-dataset-cards")
    adb = MagicMock()
    adb.screenshot.side_effect = screens
    with ExitStack() as stack:
        stack.enter_context(patch.object(commands, "_controller", return_value=adb))
        stack.enter_context(patch.object(commands, "_settle_game", return_value=DISPLAY))
        stack.enter_context(
            patch.object(
                commands, "_last_export", return_value=ExportReport(outcome="never_exported")
            )
        )
        stack.enter_context(patch.object(commands, "_tables", return_value=None))
        stack.enter_context(patch.object(commands.time, "sleep"))
        for name, value in patches.items():
            stack.enter_context(patch.object(commands, name, value))
        report = commands.cards(CardsOptions(folder=tmp_path / "cards"), run.frames)
    return report, adb


class TestTheCommand:
    def test_the_walk_keeps_every_card_and_closes_the_window(self, tmp_path: Path) -> None:
        # The avatar's window, its tab, 家鄉, a swipe, a swipe that moves nothing, the X.
        report, adb = _cards(tmp_path, [TOP, TOP, TOP, BOTTOM, BOTTOM, BOTTOM])
        folder = tmp_path / "cards" / "2026-11-29-180000-dataset-cards"
        assert (report.outcome, report.folder, report.missing) == ("collected", folder, [])
        assert report.sections == {section: len(levels) for section, levels in LEVELS.items()}
        assert report.locked == 2
        taps = [call.args[:2] for call in adb.tap.call_args_list]
        assert taps == [
            commands.PROFILE_AVATAR,
            profile.PROFILE_TAB,
            profile.HOME_TAB,
            commands.CLOSE_SETTINGS,
        ]
        assert adb.swipe.call_count == 2
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        assert len(manifest["tiles"]) == 93
        assert sorted(path.name for path in folder.glob("frame-*.png")) == [
            "frame-0.png",
            "frame-1.png",
        ]
        first = manifest["tiles"][0]
        assert (first["section"], first["file"], first["level"], first["frame"]) == (
            "heroes",
            "heroes-01.png",
            81,
            "frame-0.png",
        )
        with Image.open(folder / first["file"]) as card:
            assert card.size == (profile.SIZE, profile.SIZE)

    def test_without_an_export_or_tables_every_card_is_kept_unnamed(self, tmp_path: Path) -> None:
        report, _ = _cards(tmp_path, [TOP, TOP, TOP, BOTTOM, BOTTOM, BOTTOM])
        # Every unlocked card is doubtful; the two grey ones are counted as locked.
        assert (len(report.doubtful), report.locked) == (91, 2)
        assert {(tile.data_id, tile.certainty) for tile in report.doubtful} == {(None, "unknown")}
        assert report.exported_at is None

    @pytest.mark.parametrize(
        ("screens", "outcome"),
        [
            ([b"village", TOP], "window_shut"),
            ([TOP, (FRAMES / "hud_settings.png").read_bytes(), TOP], "profile_shut"),
        ],
    )
    def test_a_step_that_did_not_open_stops_the_walk_and_cuts_nothing(
        self, tmp_path: Path, screens: list[bytes], outcome: CardsOutcome
    ) -> None:
        with patch.object(commands, "window_open", side_effect=lambda png: png != b"village"):
            report, adb = _cards(tmp_path, screens)
        assert report.outcome == outcome
        assert adb.swipe.call_count == 0
        assert not (tmp_path / "cards").exists()

    def test_a_scroll_that_never_ends_or_loses_its_place_cuts_nothing(
        self, tmp_path: Path
    ) -> None:
        swipes = [BOTTOM] * commands.CARD_SWIPES
        report, _ = _cards(tmp_path, [TOP] * 3 + swipes + [TOP], scroll_shift=lambda _, __: 100)
        assert report.outcome == "no_bottom"
        report, _ = _cards(tmp_path, [TOP] * 3 + [BOTTOM, TOP], scroll_shift=lambda _, __: None)
        assert report.outcome == "lost_scroll"
        assert not (tmp_path / "cards").exists()

    def test_a_swipe_that_moved_nothing_short_of_the_bottom_is_made_again(
        self, tmp_path: Path
    ) -> None:
        """The game can ignore a swipe; only the picture closing the tab says the scroll ended."""
        assert not profile.scrolled_to_end(TOP)
        assert profile.scrolled_to_end(BOTTOM)
        report, adb = _cards(tmp_path, [TOP, TOP, TOP, TOP, BOTTOM, BOTTOM, BOTTOM])
        assert (report.outcome, adb.swipe.call_count) == ("collected", 3)

    def test_a_section_never_seen_whole_is_named_missing_and_the_rest_kept(
        self, tmp_path: Path
    ) -> None:
        """A walk that starts at the bottom never sees 英雄 or 部隊 whole."""
        report, _ = _cards(tmp_path, [TOP, TOP, BOTTOM, BOTTOM, BOTTOM])
        assert (report.outcome, report.missing) == ("partial", ["heroes", "units"])
        assert report.sections == {"pets": 12, "spells": 19, "guardians": 3, "siege_machines": 9}


def test_every_outcome_has_a_line_of_its_own() -> None:
    assert set(commands.CARDS_LINES) == set(get_args(CardsOutcome))
    lines = list(commands.CARDS_LINES.values())
    assert len(set(lines)) == len(lines)


def test_the_answer_says_what_was_kept_where_and_how_sure_the_names_are(tmp_path: Path) -> None:
    text = commands.cards_text(
        CardsReport(
            outcome="partial",
            folder=tmp_path,
            sections={"heroes": 6, "units": 44},
            missing=["pets"],
            locked=1,
            doubtful=[
                CardTile(
                    section="units",
                    file="units-07.png",
                    data_id=4000006,
                    zh="法師",
                    en="Wizard",
                    level=None,
                    certainty="unsure",
                    frame="frame-1.png",
                    box=(0, 0, 64, 64),
                ),
                CardTile(
                    section="units",
                    file="units-45.png",
                    level=1,
                    certainty="unknown",
                    frame="frame-1.png",
                    box=(0, 0, 64, 64),
                ),
            ],
            exported_at="2026-11-29 17:32",
        )
    )
    first, counts, missing, locked, doubtful, wizard, stranger, named, why = text.splitlines()
    assert first == f"存了 50 張卡片到 {tmp_path}"
    assert counts == "英雄 6、部隊 44"
    assert "戰寵" in missing
    assert "1 張" in locked
    assert "2 張" in doubtful
    assert "units-07.png" in wizard
    assert "法師 (Wizard)" in wizard
    assert "讀不到" in wizard
    assert "units-45.png" in stranger
    assert "對不上" in stranger
    assert "2026-11-29 17:32" in named
    assert why == commands.CARDS_LINES["partial"]
