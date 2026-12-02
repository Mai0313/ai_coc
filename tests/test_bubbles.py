"""`ai_coc dataset bubbles`: picking peak animation frames, reading `resources.csv`, hiding boat notice layers, handling optional event sprites, and writing a version's folder.

No game file is committed: every SC file and texture here is built out of the
helpers `tests/test_icons.py` and `tests/test_buildings.py` build theirs from.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, get_args
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from ai_coc import drawing, commands
from ai_coc.models import (
    RunLog,
    ScView,
    BubbleKind,
    BubbleImage,
    GameEntities,
    BubblesReport,
    BubblesOptions,
    BubblesOutcome,
    GameDataReport,
)
from ai_coc.parsers import sc
from ai_coc.parsers.gamedata import overhead_bubbles

from .test_icons import RED, BLUE, _csv, _texture
from .test_buildings import NONE, GREEN, _sc, _named

if TYPE_CHECKING:
    from typing import Any

YELLOW = (255, 255, 0, 255)
CYAN = (0, 255, 255, 255)

RESOURCES = _csv(
    ["Name", "TID", "ResourceIconExportName"],
    [
        {"Name": "Gold", "TID": "TID_GOLD", "ResourceIconExportName": "building_resources_gold"},
        {
            "Name": "Elixir",
            "TID": "TID_ELIXIR",
            "ResourceIconExportName": "building_resources_elixir",
        },
        {
            "Name": "DarkElixir",
            "TID": "TID_DARK",
            "ResourceIconExportName": "building_resources_dark_elixir",
        },
        {
            "Name": "Gold2",
            "TID": "TID_GOLD2",
            "ResourceIconExportName": "building_resources_gold2",
        },
        {
            "Name": "Elixir2",
            "TID": "TID_ELIXIR2",
            "ResourceIconExportName": "building_resources_elixir2",
        },
        {
            "Name": "Diamonds",
            "TID": "TID_GEMS",
            "ResourceIconExportName": "building_resources_gem",
        },
        {
            "Name": "CapitalResource",
            "TID": "TID_CAP",
            "ResourceIconExportName": "building_resources_capital_gold",
        },
        {
            "Name": "SourElixir",
            "TID": "TID_SOUR",
            "ResourceIconExportName": "building_resources_sour_elixir",
        },
        # Ignored: not in RESOURCE_BUBBLES, or no ResourceIconExportName.
        {"Name": "Other", "TID": "TID_OTHER", "ResourceIconExportName": "other_icon"},
    ],
)

TEXTS_EN = _csv(
    ["TID", "EN"],
    [
        {"TID": "TID_GOLD", "EN": "Gold"},
        {"TID": "TID_ELIXIR", "EN": "Elixir"},
        {"TID": "TID_DARK", "EN": "Dark Elixir"},
        {"TID": "TID_GOLD2", "EN": "Builder Gold"},
        {"TID": "TID_ELIXIR2", "EN": "Builder Elixir"},
        {"TID": "TID_GEMS", "EN": "Gems"},
        {"TID": "TID_CAP", "EN": "Capital Gold"},
        {"TID": "TID_SOUR", "EN": "Sour Elixir"},
        {"TID": "TID_TREASURY_WINDOW_TITLE", "EN": "Treasury"},
        {"TID": "TID_BUILDING_VILLAGER_APPRENTICE", "EN": "Helper Hut"},
        {"TID": "TID_VILLAGE_OBJECT_SHIP", "EN": "Boat"},
        {"TID": "TID_BUILDING_CLOCK_TOWER", "EN": "Clock Tower"},
        {"TID": "TID_BB_LOOT_CART_POPUP_TITLE", "EN": "Elixir Cart"},
    ],
)

TEXTS_ZH = _csv(
    ["TID", "CNT"],
    [
        {"TID": "TID_GOLD", "CNT": "金幣"},
        {"TID": "TID_ELIXIR", "CNT": "聖水"},
        {"TID": "TID_DARK", "CNT": "闇黑重油"},
        {"TID": "TID_GOLD2", "CNT": "建築大師金幣"},
        {"TID": "TID_ELIXIR2", "CNT": "建築大師聖水"},
        {"TID": "TID_GEMS", "CNT": "寶石"},
        {"TID": "TID_CAP", "CNT": "首都金幣"},
        {"TID": "TID_SOUR", "CNT": "酸聖水"},
        {"TID": "TID_TREASURY_WINDOW_TITLE", "CNT": "寶庫"},
        {"TID": "TID_BUILDING_VILLAGER_APPRENTICE", "CNT": "幫手小屋"},
        {"TID": "TID_VILLAGE_OBJECT_SHIP", "CNT": "帆船"},
        {"TID": "TID_BUILDING_CLOCK_TOWER", "CNT": "時光鐘樓"},
        {"TID": "TID_BB_LOOT_CART_POPUP_TITLE", "CNT": "聖水車"},
    ],
)

UI_SINGLE_FRAME_EXPORTS = [
    "building_resources_gold",
    "building_resources_gold_full",
    "building_resources_elixir",
    "building_resources_elixir_full",
    "building_resources_dark_elixir",
    "building_resources_dark_elixir_full",
    "building_resources_gold2",
    "building_resources_gold2_full",
    "building_resources_elixir2",
    "building_resources_elixir2_full",
    "building_resources_gem",
    "building_resources_gem_full",
    "building_resources_capital_gold",
    "building_resources_capital_gold_full",
    "building_resources_sour_elixir",
    "building_resources_sour_elixir_full",
    "building_resources_treasury_full",
    "building_clock_tower_boost_now",
    "building_upgrade_available",
    "building_generic_claim",
    "building_generic_notification",
    "building_resources_event",
    "building_resources_claim_item",
    "building_clan_games_task",
    "building_hero_journey_task",
    "clocktower_progress_bar",
    "training_progress_bar",
    "request_cool_down_bar",
    "small_bubble",
    "big_bubble",
    "big_bubble2",
    "big_bubble3",
    "big_bubble_resource_full",
    "loot_bubble_2_res",
    "loot_bubble_3_res",
    "loot_bubble_collect_multiply",
]


def _ui_sc() -> bytes:
    """An `sc/ui.sc` holding single-frame bubbles, animated `villager_ready` and `villager_bubble`, a multi-frame progress bar, and the 3-layer `change_village` boat."""
    strings = [
        "",
        *UI_SINGLE_FRAME_EXPORTS,
        "building_resources_villager_ready",
        "villager_bubble",
        "building_progress_bar",
        "change_village",
        "v1_army_notice",
        "v2_army_notice",
    ]
    exports: dict[str, int] = {}
    clips: dict[
        int, tuple[list[tuple[int, str | None, int]], list[list[tuple[int, int, int]]]]
    ] = {}
    clip_id = 10
    for name in UI_SINGLE_FRAME_EXPORTS:
        exports[name] = clip_id
        # Shape 1 (red) at (-3, -4) so anchor is (3, 4).
        clips[clip_id] = ([(1, None, 0)], [[(0, 0, NONE)]])
        clip_id += 1
    # Animated clip with empty frame 0: frames 2-4 have 2 elements (peak -> midpoint frame 3).
    exports["building_resources_villager_ready"] = clip_id
    clips[clip_id] = (
        [(1, None, 0), (2, None, 0)],
        [
            [],
            [],
            [(0, NONE, NONE), (1, NONE, NONE)],
            [(0, NONE, NONE), (1, 1, NONE)],
            [(0, NONE, NONE), (1, NONE, NONE)],
            [(0, NONE, NONE)],
        ],
    )
    clip_id += 1
    # Multi-frame clip with non-empty frame 0 (like real `villager_bubble` whose frame 0 has 1 faded element
    # and peak frames have 2 elements): peak frames 1-3 -> midpoint frame 2 draws shape 2 (blue) over shape 1.
    exports["villager_bubble"] = clip_id
    clips[clip_id] = (
        [(1, None, 0), (2, None, 0)],
        [
            [(0, NONE, NONE)],
            [(0, NONE, NONE), (1, NONE, NONE)],
            [(0, NONE, NONE), (1, 1, NONE)],
            [(0, NONE, NONE), (1, NONE, NONE)],
        ],
    )
    clip_id += 1
    # Uniform multi-frame progress bar (4 frames, 1 element each): midpoint frame 2 draws blue instead of red.
    exports["building_progress_bar"] = clip_id
    clips[clip_id] = (
        [(1, None, 0), (2, None, 0)],
        [[(0, NONE, NONE)], [(0, NONE, NONE)], [(1, NONE, NONE)], [(0, NONE, NONE)]],
    )
    clip_id += 1
    # Boat marker: base red (shape 1), v1_army_notice green (shape 3), v2_army_notice blue (shape 2).
    exports["change_village"] = clip_id
    clips[clip_id] = (
        [(1, None, 0), (3, "v1_army_notice", 0), (2, "v2_army_notice", 0)],
        [[(0, NONE, NONE), (1, NONE, NONE), (2, NONE, NONE)]],
    )
    return _sc(
        strings,
        exports,
        {1: (0, 10.0), 2: (1, 10.0), 3: (2, 10.0)},
        clips,
        [(1.0, 0.0, 0.0, 1.0, -3.0, -4.0), (1.0, 0.0, 0.0, 1.0, 10.0, 0.0)],
        [],
        [_named("ui_0.sctx"), _named("ui_1.sctx"), _named("ui_2.sctx")],
    )


def _ui_bb2_sc() -> bytes:
    """An `sc/ui_bb2.sc` holding `currently_attacked` drawn from texture `ui_bb2_0.sctx`."""
    return _sc(
        ["", "currently_attacked"],
        {"currently_attacked": 10},
        {1: (0, 12.0)},
        {10: ([(1, None, 0)], [[(0, NONE, NONE)]])},
        [],
        [],
        [_named("ui_bb2_0.sctx")],
    )


def _medal_event_sc() -> bytes:
    """An `sc/medal_event_supertroop.sc` holding the two medal elixir exports."""
    return _sc(
        ["", "me_building_resources_elixir", "me_building_resources_elixir_full"],
        {"me_building_resources_elixir": 10, "me_building_resources_elixir_full": 11},
        {1: (0, 14.0)},
        {10: ([(1, None, 0)], [[(0, NONE, NONE)]]), 11: ([(1, None, 0)], [[(0, NONE, NONE)]])},
        [],
        [],
        [_named("medal_event_supertroop_0.sctx")],
    )


def _files() -> dict[str, bytes]:
    return {
        "sc/ui.sc": _ui_sc(),
        "sc/ui_0.sctx": _texture(RED),
        "sc/ui_1.sctx": _texture(BLUE),
        "sc/ui_2.sctx": _texture(GREEN),
        "sc/ui_bb2.sc": _ui_bb2_sc(),
        "sc/ui_bb2_0.sctx": _texture(YELLOW),
        "sc/medal_event_supertroop.sc": _medal_event_sc(),
        "sc/medal_event_supertroop_0.sctx": _texture(CYAN),
    }


def _tables_folder(root: Path, version: str) -> GameDataReport:
    folder = root / "game_data" / version
    folder.mkdir(parents=True)
    (folder / "cnt.csv").write_text(TEXTS_ZH, encoding="utf-8")
    (folder / "texts.csv").write_text(TEXTS_EN, encoding="utf-8")
    return GameDataReport(
        outcome="cached",
        installed=version,
        directory=folder,
        tables=GameEntities(game_version=version, reading=0, halls={}, entities=[]),
    )


def _run(
    tmp_path: Path, data: GameDataReport, files: dict[str, bytes], resources: str = RESOURCES
) -> tuple[BubblesReport, Any]:
    with (
        patch.object(commands, "_attached"),
        patch.object(commands, "game_data", return_value=data),
        patch.object(commands, "pack_tables", return_value={"resources": resources}),
        patch.object(
            commands,
            "attachments",
            side_effect=lambda _, wanted: {
                path: blob for path, blob in files.items() if wanted(path)
            },
        ) as fetched,
    ):
        report = commands.bubbles(
            BubblesOptions(folder=tmp_path / "dataset"), RunLog(directory=tmp_path / "run").frames
        )
    return report, fetched


def test_peak_frame_picks_midpoint_of_peak_elements_for_any_multi_frame_clip() -> None:
    movie = sc.read_movie(_ui_sc())
    # Single-frame clip stays on frame 0.
    assert sc.peak_frame(movie, "building_resources_gold") == 0
    # Empty frame 0 -> midpoint of peak frames 2, 3, 4 is frame 3.
    assert sc.peak_frame(movie, "building_resources_villager_ready") == 3
    # Non-empty frame 0 with higher peak later -> midpoint of peak frames 1, 2, 3 is frame 2.
    assert sc.peak_frame(movie, "villager_bubble") == 2
    # Uniform element counts across all 4 frames -> midpoint frame 2 (50% fill on progress bars).
    assert sc.peak_frame(movie, "building_progress_bar") == 2
    textures = [
        sc.read_texture(_texture(RED)),
        sc.read_texture(_texture(BLUE)),
        sc.read_texture(_texture(GREEN)),
    ]
    assert (
        sc.drawn(movie, "building_resources_villager_ready", textures.__getitem__, ScView())
        is None
    )
    drawn_peak = sc.drawn(
        movie, "building_resources_villager_ready", textures.__getitem__, ScView(frame=3)
    )
    assert drawn_peak is not None
    assert drawn_peak[0].size == (20, 10)
    assert (drawn_peak[0].getpixel((5, 5)), drawn_peak[0].getpixel((15, 5))) == (RED, BLUE)


def test_peak_frame_returns_zero_for_all_empty_clip() -> None:
    empty = sc.read_movie(
        _sc(
            ["", "blank"],
            {"blank": 10},
            {1: (0, 10.0)},
            {10: ([(1, None, 0)], [[], []])},
            [],
            [],
            [],
        )
    )
    assert sc.peak_frame(empty, "blank") == 0


def test_overhead_bubbles_builds_all_forty_five_specs_across_six_kinds() -> None:
    specs = overhead_bubbles(TEXTS_ZH, TEXTS_EN, RESOURCES)
    assert len(specs) == 45
    by_id = {spec.class_id: spec for spec in specs}
    assert set(by_id) == {
        # 6 day collectors
        "day_gold",
        "day_gold_full",
        "day_elixir",
        "day_elixir_full",
        "day_dark_elixir",
        "day_dark_elixir_full",
        # 6 night collectors
        "night_gold",
        "night_gold_full",
        "night_elixir",
        "night_elixir_full",
        "night_gem",
        "night_gem_full",
        # 9 markers (5 day, 3 night, 1 shared)
        "day_capital_resource",
        "day_capital_resource_full",
        "day_treasury_full",
        "day_villager_ready",
        "day_boat_notice",
        "night_clock_tower_boost",
        "night_cart_attacked",
        "night_boat_notice",
        "boat",
        # 3 notices
        "upgrade_available",
        "generic_claim",
        "generic_notification",
        # 8 events
        "day_sour_elixir",
        "day_sour_elixir_full",
        "day_medal_elixir",
        "day_medal_elixir_full",
        "event_calendar",
        "event_claim_item",
        "day_clan_games_task",
        "day_hero_journey_task",
        # 4 progress bars
        "building_progress_bar",
        "night_clock_tower_progress_bar",
        "training_progress_bar",
        "day_request_cooldown_bar",
        # 9 text bubbles
        "small_bubble",
        "big_bubble",
        "big_bubble2",
        "big_bubble3",
        "resource_full_bubble",
        "day_loot_2_res",
        "day_loot_3_res",
        "day_loot_multiply",
        "villager_bubble",
    }
    gold = by_id["day_gold"]
    assert (gold.world, gold.kind, gold.stem, gold.full, gold.en, gold.zh, gold.export) == (
        "day",
        "collector",
        "gold",
        False,
        "Gold",
        "金幣",
        "building_resources_gold",
    )
    sour = by_id["day_sour_elixir_full"]
    assert (sour.world, sour.kind, sour.full, sour.en, sour.zh, sour.export) == (
        "day",
        "event",
        True,
        "Sour Elixir",
        "酸聖水",
        "building_resources_sour_elixir_full",
    )
    assert by_id["day_medal_elixir"].swf == "sc/medal_event_supertroop.sc"
    assert by_id["night_cart_attacked"].swf == "sc/ui_bb2.sc"
    assert by_id["day_boat_notice"].hidden == ("v1_army_notice",)
    assert by_id["night_boat_notice"].hidden == ("v2_army_notice",)
    assert by_id["boat"].hidden == ("v1_army_notice", "v2_army_notice")
    assert by_id["resource_full_bubble"].full is True
    assert (by_id["upgrade_available"].en, by_id["upgrade_available"].zh) == (None, None)
    # A resource missing ResourceIconExportName is skipped without failing the fixed 29 specs.
    partial = _csv(
        ["Name", "TID", "ResourceIconExportName"], [{"Name": "Gold", "TID": "TID_GOLD"}]
    )
    assert len(overhead_bubbles(TEXTS_ZH, TEXTS_EN, partial)) == 29


def test_a_run_writes_all_forty_five_bubbles_in_one_attachment_scan_and_replaces_on_rerun(
    tmp_path: Path,
) -> None:
    data = _tables_folder(tmp_path, "19.32.4")
    report, fetched = _run(tmp_path, data, _files())
    fetched.assert_called_once()
    folder = tmp_path / "dataset" / "19.32.4"
    assert (report.outcome, report.folder, report.game_version, report.missing) == (
        "collected",
        folder,
        "19.32.4",
        [],
    )
    assert report.counts == {
        "day/collector": 6,
        "day/marker": 5,
        "day/event": 6,
        "day/bar": 1,
        "day/text_bubble": 3,
        "night/collector": 6,
        "night/marker": 3,
        "night/bar": 1,
        "shared/marker": 1,
        "shared/notice": 3,
        "shared/event": 2,
        "shared/bar": 2,
        "shared/text_bubble": 6,
    }
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["game_version"] == "19.32.4"
    bubbles = {one["class_id"]: BubbleImage.model_validate(one) for one in manifest["bubbles"]}
    assert len(bubbles) == 45
    assert (bubbles["day_gold"].anchor, bubbles["day_gold"].size) == ((3, 4), (10, 10))
    # Animated clips (`villager_ready` and `villager_bubble`) rendered from their peak frames.
    for rel in ("day/marker/villager_ready.png", "shared/text_bubble/villager.png"):
        with Image.open(folder / rel) as pic:
            assert pic.size == (20, 10)
            assert (pic.getpixel((5, 5)), pic.getpixel((15, 5))) == (RED, BLUE)
    # Multi-frame progress bar rendered at midpoint frame 2 (blue).
    with Image.open(folder / "shared/bar/building_progress.png") as pic:
        assert pic.getpixel((5, 5)) == BLUE
    # Boat variants hide the right notice layer: day shows v2 (blue), night shows v1 (green), shared shows base (red).
    with Image.open(folder / "day/marker/boat_notice.png") as pic:
        assert pic.getpixel((5, 5)) == BLUE
    with Image.open(folder / "night/marker/boat_notice.png") as pic:
        assert pic.getpixel((5, 5)) == GREEN
    with Image.open(folder / "shared/marker/boat.png") as pic:
        assert pic.getpixel((5, 5)) == RED
    # Extra SWF exports pulled in the same scan.
    with Image.open(folder / "night/marker/cart_attacked.png") as pic:
        assert (pic.size, pic.getpixel((5, 5))) == ((12, 12), YELLOW)
    with Image.open(folder / "day/event/medal_elixir.png") as pic:
        assert (pic.size, pic.getpixel((5, 5))) == ((14, 14), CYAN)
    with Image.open(folder / commands.ICON_OVERVIEW) as overview:
        assert overview.width == 2 * 12 + 18 * 76 - 4
    text = commands.answer_text(report)
    assert text is not None
    assert "45 張" in text
    assert str(folder / commands.ICON_OVERVIEW) in text
    # Re-running replaces the version folder whole and removes stale files.
    (folder / "stale.png").write_bytes(b"old")
    again, _ = _run(tmp_path, data, _files())
    assert again.outcome == "collected"
    assert not (folder / "stale.png").exists()
    assert not (folder.parent / "19.32.4.partial").exists()


def test_absent_event_sprite_is_reported_missing_while_writing_the_rest(tmp_path: Path) -> None:
    data = _tables_folder(tmp_path, "19.32.4")
    without_event = {
        path: blob for path, blob in _files().items() if "medal_event_supertroop" not in path
    }
    report, _ = _run(tmp_path, data, without_event)
    assert report.outcome == "collected"
    assert sum(report.counts.values()) == 43
    assert report.missing == ["me_building_resources_elixir", "me_building_resources_elixir_full"]


def test_nothing_is_written_on_stale_tables_missing_sprites_or_unwritable_folder(
    tmp_path: Path,
) -> None:
    data = _tables_folder(tmp_path, "19.32.4")
    behind = data.model_copy(update={"outcome": "fallback", "installed": "19.40.1"})
    assert _run(tmp_path / "behind", behind, _files())[0].outcome == "stale_tables"
    assert _run(tmp_path / "empty", data, {})[0].outcome == "no_bubbles"
    # Missing a texture referenced by sc/ui.sc means sc/ui.sc cannot draw; the other SWFs still draw.
    partial_files = {path: blob for path, blob in _files().items() if path != "sc/ui_1.sctx"}
    partial, _ = _run(tmp_path / "partial", data, partial_files)
    assert partial.outcome == "collected"
    assert partial.counts == {"night/marker": 1, "day/event": 2}
    assert "sc/ui.sc" in partial.missing
    assert "building_resources_gold" in partial.missing
    # Corrupted SC files mean no movies read at all.
    broken = {
        **_files(),
        "sc/ui.sc": b"not-sc",
        "sc/ui_bb2.sc": b"not-sc",
        "sc/medal_event_supertroop.sc": b"not-sc",
    }
    assert _run(tmp_path / "broken", data, broken)[0].outcome == "no_bubbles"
    assert not (tmp_path / "broken" / "dataset").exists()
    # Unwritable swap preserves the existing version folder intact.
    _run(tmp_path / "swap", data, _files())
    folder = tmp_path / "swap" / "dataset" / "19.32.4"
    (folder / "kept.png").write_bytes(b"old")
    real = Path.rename

    def refused(self: Path, target: Path) -> Path:
        if self.name.endswith(".partial"):
            raise PermissionError("held open")
        return real(self, target)

    with patch.object(Path, "rename", refused):
        assert _run(tmp_path / "swap", data, _files())[0].outcome == "unwritable"
    assert (folder / "kept.png").read_bytes() == b"old"
    assert (folder / "manifest.json").exists()


def test_the_bubble_overview_orders_blocks_by_world_and_kind(tmp_path: Path) -> None:
    def bubble(
        file: str, world: str, kind: str, class_id: str, colour: tuple[int, ...]
    ) -> BubbleImage:
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (20, 20), colour).save(tmp_path / file)
        return BubbleImage.model_validate({
            "file": file,
            "world": world,
            "kind": kind,
            "class_id": class_id,
            "name": class_id,
            "en": None,
            "zh": None,
            "full": False,
            "swf": "sc/ui.sc",
            "export": "x",
            "anchor": (0, 0),
            "size": (20, 20),
        })

    items = [
        bubble("shared/text_bubble/s.png", "shared", "text_bubble", "small_bubble", BLUE),
        bubble("day/collector/g.png", "day", "collector", "day_gold", RED),
        bubble("night/bar/c.png", "night", "bar", "night_clock_tower_progress_bar", GREEN),
    ]
    sheet = drawing.bubble_overview(tmp_path, items)
    # Three blocks of one row each: day/collector (red), night/bar (green), shared/text_bubble (blue).
    assert sheet.size == (2 * 12 + 18 * 76 - 4, 12 + 3 * (28 + 76 + 12))
    assert sheet.getpixel((48, 12 + 28 + 36)) == RED[:3]
    assert sheet.getpixel((48, 12 + (28 + 76 + 12) + 28 + 36)) == GREEN[:3]
    assert sheet.getpixel((48, 12 + 2 * (28 + 76 + 12) + 28 + 36)) == BLUE[:3]


def test_every_outcome_and_kind_has_a_label_of_its_own() -> None:
    assert set(commands.BUBBLES_LINES) == set(get_args(BubblesOutcome))
    lines = list(commands.BUBBLES_LINES.values())
    assert len(set(lines)) == len(lines)
    assert set(commands.BUBBLE_KINDS) == set(get_args(BubbleKind))


def test_the_answer_counts_each_world_and_kind_and_names_what_did_not_draw(tmp_path: Path) -> None:
    text = commands.bubbles_text(
        BubblesReport(
            outcome="collected",
            game_version="19.32.4",
            folder=tmp_path,
            counts={"day/collector": 6, "day/event": 6, "night/bar": 1, "shared/text_bubble": 6},
            missing=["currently_attacked"],
        )
    )
    first, day, night, shared, overview, missing, why = text.splitlines()
    assert "19 張" in first
    assert "19.32.4" in first
    assert day == "日世界: 採集器 6、活動 6"
    assert night == "夜世界: 進度條 1"
    assert shared == "共用: 文字氣泡 6"
    assert str(tmp_path / commands.ICON_OVERVIEW) in overview
    assert "currently_attacked" in missing
    assert why == commands.BUBBLES_LINES["collected"]
