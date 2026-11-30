"""`ai_coc dataset buildings`: the renderer's named frames, hidden layers, colour transforms, blending and textures, the tables' buildings, and writing a version's folder.

No game file is committed: every SC file and texture here is built out of a
hand-written FlatBuffers layout and constant-colour ASTC blocks, with the
helpers `tests/test_icons.py` builds its own from.
"""

from __future__ import annotations

import sys
import json
import struct
from typing import TYPE_CHECKING, Any, get_args
from unittest.mock import patch

from PIL import Image
import pytest
import zstandard

from ai_coc import drawing, commands
from ai_coc.models import (
    RunLog,
    ScView,
    ScMovie,
    ArtImage,
    GameEntities,
    GameDataReport,
    BuildingsReport,
    BuildingsOptions,
    BuildingsOutcome,
)
from ai_coc.parsers import sc
from ai_coc.parsers.gamedata import building_art

from .test_icons import RED, BLUE, Spec, _csv, _quad, _u16s, _layout, _texture

if TYPE_CHECKING:
    from pathlib import Path

GREEN = (0, 255, 0, 255)
NONE = 0xFFFF


Clips = dict[int, tuple[list[tuple[int, str | None, int]], list[list[tuple[int, int, int]]]]]


def _sc(  # noqa: PLR0913, PLR0917 - one argument per chunk of the file, in the file's order
    strings: list[str],
    exports: dict[str, int],
    shapes: dict[int, tuple[int, float]],
    clips: Clips,
    matrices: list[tuple[float, ...]],
    colours: list[tuple[int, ...]],
    textures: list[Spec | None],
) -> bytes:
    """An SC version 6 file.

    `shapes` maps an id to (texture, size): one square at the origin.
    `clips` maps an id to its children, each (child id, name, blend), and its
    frames, each a list of elements (child index, matrix, colour).
    `textures` is each texture's descriptor table, None for none.
    """
    names = {name: k for k, name in enumerate(strings)}
    points = b""
    first_point = {}
    for id_, (_, size) in shapes.items():
        first_point[id_] = len(points) // 12
        points += struct.pack("<ffHHffHHffHHffHH", *_quad(size, (0, 65535), (0, 65535)))
    elements: list[int] = []
    clip_tables = []
    for id_, (children, frames) in clips.items():
        first = len(elements)
        for frame in frames:
            for element in frame:
                elements.extend(element)
        clip_tables.append([
            ("u32", id_),
            None,
            None,
            None,
            None,
            _u16s([child for child, _, _ in children]),
            (
                "raw",
                (
                    len(children),
                    struct.pack(
                        f"<{len(children)}I",
                        *(0xFFFFFFFF if name is None else names[name] for _, name, _ in children),
                    ),
                ),
            ),
            ("raw", (len(children), bytes(blend for _, _, blend in children))),
            ("raw", (len(frames), b"".join(struct.pack("<II", len(f), 0) for f in frames))),
            ("u32", first),
        ])
    resources: list[Spec | None] = [
        ("strings", strings),
        None,
        None,
        None,
        _u16s(elements),
        ("raw", (len(points), points)),
        (
            "tables",
            [
                [
                    ("raw", (len(matrices), b"".join(struct.pack("<6f", *m) for m in matrices))),
                    ("raw", (len(colours), b"".join(struct.pack("<7B", *c) for c in colours))),
                ]
            ],
        ),
    ]
    export_table: list[Spec | None] = [
        _u16s(list(exports.values())),
        ("raw", (len(exports), struct.pack(f"<{len(exports)}I", *(names[n] for n in exports)))),
    ]
    shape_tables = [
        [("u32", id_), ("raw", (1, struct.pack("<4I", 0, texture, 4, first_point[id_])))]
        for id_, (texture, _) in shapes.items()
    ]
    chunks = [
        _layout(resources),
        _layout(export_table),
        _layout([]),
        _layout([("tables", shape_tables)]),
        _layout([("tables", clip_tables)]),
        _layout([]),
        _layout([("tables", [[None, None if t is None else ("table", t)] for t in textures])]),
    ]
    body = b"".join(struct.pack("<I", len(chunk)) + chunk for chunk in chunks)
    return (
        b"SC"
        + struct.pack("<I", 6)
        + bytes(2)
        + struct.pack("<I", 6)
        + b"header"
        + zstandard.ZstdCompressor().compress(body)
    )


def _named(file: str) -> list[Spec | None]:
    """A texture descriptor naming its `.sctx` file."""
    return [None, None, None, None, None, ("raw", (len(file), file.encode()))]


def _carried(blob: bytes) -> list[Spec | None]:
    """A texture descriptor carrying its `.sctx` bytes."""
    return [None, None, None, None, ("raw", (len(blob), blob))]


SHIFT = (1.0, 0.0, 0.0, 1.0, 10.0, 0.0)
LIFT = (1.0, 0.0, 0.0, 1.0, -5.0, 2.0)
DOUBLE = (2.0, 0.0, 0.0, 2.0, -5.0, 2.0)
STRINGS = [
    "",
    "cannon_1",
    "cannon_2",
    "cannon_3",
    "turret",
    "gearup",
    "wall_1",
    "wall_1_1",
    "tree",
    "deco_a",
    "tinted",
    "glow",
    "faded",
    "cannon_4",
]


def _buildings_sc() -> bytes:
    """Cannons 1 and 2 drawn alike and 3 and 4 twice their size, each a red square under a blue turret of four frames and a green gear-up lever; a wall level with its post and one link; a tree; and three clips testing colour and blending.

    The turret's frames 0 and 1 draw it on the square, 2 and 3 ten units right.
    """
    turret = (
        [(2, None, 0)],
        [[(0, NONE, NONE)], [(0, NONE, NONE)], [(0, 0, NONE)], [(0, 0, NONE)]],
    )

    def cannon(
        matrix: int,
    ) -> tuple[list[tuple[int, str | None, int]], list[list[tuple[int, int, int]]]]:
        return (
            [(1, None, 0), (20, "turret", 0), (3, "gearup", 0)],
            [[(0, matrix, NONE), (1, 1, NONE), (2, 1, NONE)]],
        )

    return _sc(
        STRINGS,
        {
            "cannon_1": 10,
            "cannon_2": 11,
            "cannon_3": 12,
            "wall_1": 13,
            "wall_1_1": 14,
            "tree": 15,
            "tinted": 16,
            "glow": 17,
            "faded": 18,
            "cannon_4": 19,
        },
        {1: (0, 10.0), 2: (1, 10.0), 3: (2, 10.0)},
        {
            20: turret,
            10: cannon(1),
            11: cannon(1),
            12: cannon(2),
            13: ([(1, None, 0)], [[(0, NONE, NONE)]]),
            14: ([(1, None, 0), (2, None, 0)], [[(0, NONE, NONE), (1, 0, NONE)]]),
            15: ([(3, None, 0)], [[(0, NONE, NONE)]]),
            16: ([(1, None, 0)], [[(0, NONE, 0)]]),
            17: ([(1, None, 0), (2, None, 8)], [[(0, NONE, NONE), (1, NONE, NONE)]]),
            18: ([(1, None, 0), (2, None, 0)], [[(0, NONE, NONE), (1, NONE, 1)]]),
            19: cannon(2),
        },
        [SHIFT, LIFT, DOUBLE],
        [(128, 128, 128, 255, 0, 0, 0), (255, 255, 255, 0, 0, 0, 0)],
        [_named("b_0.sctx"), _named("b_1.sctx"), _named("b_2.sctx")],
    )


def _textures() -> dict[str, bytes]:
    return {
        "sc/b_0.sctx": _texture(RED),
        "sc/b_1.sctx": _texture(BLUE),
        "sc/b_2.sctx": _texture(GREEN),
    }


def _movie() -> tuple[ScMovie, Any]:
    movie = sc.read_movie(_buildings_sc())
    textures = [sc.read_texture(_textures()[f"sc/{source.file}"]) for source in movie.sources]
    return movie, textures.__getitem__


def test_a_movie_names_its_children_and_where_its_textures_come_from() -> None:
    movie = sc.read_movie(_buildings_sc())
    assert movie.clips[10].names == [None, "turret", "gearup"]
    assert movie.clips[17].blends == [0, 8]
    assert [source.file for source in movie.sources] == ["b_0.sctx", "b_1.sctx", "b_2.sctx"]
    # The lever is a shape, not a clip, so it has no frames to play.
    assert sc.clip_frames(movie, "cannon_1") == {"turret": 4}


def test_a_named_child_plays_the_frame_it_is_given_and_a_hidden_one_is_left_out() -> None:
    movie, texture = _movie()
    plain = sc.drawn(movie, "cannon_1", texture, ScView(hidden=("gearup",)))
    turned = sc.drawn(movie, "cannon_1", texture, ScView(frames={"turret": 2}, hidden=("gearup",)))
    lever = sc.drawn(movie, "cannon_1", texture, ScView())
    assert plain is not None
    assert turned is not None
    assert lever is not None
    # The square sits at (-5, 2), so the origin is 5 px in and 2 px above the picture.
    assert (plain[0].size, plain[1]) == ((10, 10), (5, -2))
    assert plain[0].getpixel((5, 5)) == (*BLUE[:3], 255)
    # Turned, the turret stands 10 units right of the square.
    assert turned[0].size == (20, 10)
    assert (turned[0].getpixel((2, 5)), turned[0].getpixel((15, 5))) == (RED, BLUE)
    assert lever[0].getpixel((5, 5)) == GREEN


def test_without_a_view_a_long_child_clip_is_left_out_as_the_icons_need() -> None:
    movie, texture = _movie()
    long_turret = movie.clips[20].model_copy(update={"frames": [1] * sc.RUNTIME_FRAMES})
    movie = movie.model_copy(update={"clips": {**movie.clips, 20: long_turret}})
    icon = sc.render(movie, "cannon_1", texture)
    assert icon is not None
    assert icon.getpixel((5, 5)) == GREEN
    building = sc.drawn(movie, "cannon_1", texture, ScView(hidden=("gearup",)))
    assert building is not None
    assert building[0].getpixel((5, 5)) == BLUE


def test_a_view_draws_colour_transforms_and_blend_eight_and_the_icons_draw_neither() -> None:
    movie, texture = _movie()

    def pixel(name: str, view: ScView | None) -> tuple[int, ...]:
        picture = sc.drawn(movie, name, texture, view)
        assert picture is not None
        return picture[0].getpixel((5, 5))

    assert pixel("tinted", ScView()) == (128, 0, 0, 255)
    assert pixel("glow", ScView()) == (255, 0, 255, 255)
    # A child at alpha 0 draws nothing over the square.
    assert pixel("faded", ScView()) == RED
    # The card icons were checked drawn plain: no tint, the glow covering.
    assert pixel("tinted", None) == RED
    assert pixel("glow", None) == BLUE
    assert pixel("faded", None) == BLUE


def test_a_texture_the_file_carries_and_one_whose_pixels_are_compressed_both_read() -> None:
    carried = _sc(
        ["", "ground"],
        {"ground": 10},
        {1: (0, 10.0)},
        {10: ([(1, None, 0)], [[(0, NONE, NONE)]])},
        [],
        [],
        [_carried(_texture(BLUE))],
    )
    movie = sc.read_movie(carried)
    assert movie.sources[0].file is None
    assert movie.sources[0].data is not None
    assert sc.read_texture(movie.sources[0].data).convert("RGBA").getpixel((1, 1)) == BLUE
    plain = _texture(RED)
    # Four 16-byte blocks for the 8x8 picture, which the header counts.
    pixels, header = plain[-64:], plain[:-64]
    compressed = header + zstandard.ZstdCompressor().compress(pixels)
    assert len(compressed) < len(plain)
    assert sc.read_texture(compressed).convert("RGBA").getpixel((6, 6)) == RED
    with pytest.raises(sc.ScError):
        sc.read_texture(header + pixels[:4])


BUILDING_COLUMNS = [
    "Name",
    "GlobalID",
    "BuildingLevel",
    "TID",
    "BuildingClass",
    "SWF",
    "ExportName",
    "AlternateExportName",
    "Width",
    "Height",
    "VillageType",
]
BUILDINGS = _csv(
    BUILDING_COLUMNS,
    [
        {
            "Name": "Cannon",
            "GlobalID": "1000008",
            "BuildingLevel": "1",
            "TID": "TID_CANNON",
            "BuildingClass": "Defense",
            "SWF": "sc/b.sc",
            "ExportName": "cannon_1",
            "Width": "3",
            "Height": "3",
        },
        {"BuildingLevel": "2", "ExportName": "cannon_2"},
        {"BuildingLevel": "3", "ExportName": "cannon_3"},
        {"BuildingLevel": "4", "ExportName": "cannon_4", "AlternateExportName": "cannon_1"},
        {
            "Name": "Hut",
            "GlobalID": "1000020",
            "BuildingLevel": "1",
            "BuildingClass": "Worker",
            "SWF": "sc/b.sc",
            "ExportName": "tree",
            "Width": "2",
            "Height": "2",
        },
        {"BuildingLevel": "2", "ExportName": "wall_1"},
        {"BuildingLevel": "3", "ExportName": "nope"},
        {"BuildingLevel": "4", "ExportName": "wall_1"},
        {"BuildingLevel": "5", "ExportName": "wall_1"},
        {
            "Name": "Wall",
            "GlobalID": "1000010",
            "BuildingLevel": "1",
            "BuildingClass": "Wall",
            "SWF": "sc/b.sc",
            "ExportName": "wall_1",
            "Width": "1",
            "Height": "1",
        },
        {
            "Name": "Tutorial Cannon",
            "BuildingClass": "Npc",
            "SWF": "sc/b.sc",
            "ExportName": "cannon_1",
        },
        {
            "Name": "Unused2",
            "BuildingClass": "Defense",
            "SWF": "sc/b.sc",
            "ExportName": "cannon_1",
        },
        {
            "Name": "BB Cannon",
            "GlobalID": "1000040",
            "BuildingLevel": "1",
            "BuildingClass": "Defense",
            "SWF": "sc/b.sc",
            "ExportName": "cannon_1",
            "Width": "3",
            "Height": "3",
            "VillageType": "1",
        },
    ],
)
TRAPS = _csv(
    ["Name", "GlobalID", "Level", "SWF", "ExportName", "Width", "Height", "Disabled"],
    [
        {
            "Name": "Bomb",
            "GlobalID": "12000000",
            "Level": "1",
            "SWF": "sc/b.sc",
            "ExportName": "tree",
        },
        {
            "Name": "Old",
            "GlobalID": "12000001",
            "Level": "1",
            "SWF": "sc/b.sc",
            "ExportName": "tree",
            "Disabled": "TRUE",
        },
    ],
)
OBSTACLES = _csv(
    ["Name", "TID", "SWF", "ExportName", "Width", "Height", "GlobalID"],
    [
        {
            "Name": "Pine Tree",
            "TID": "TID_TREE",
            "SWF": "sc/b.sc",
            "ExportName": "tree",
            "Width": "2",
            "Height": "2",
            "GlobalID": "8000000",
        }
    ],
)
BACKGROUNDS = _csv(
    ["Name", "HomeType", "TID", "SWF", "Foreground", "BaseSWF"],
    [
        {
            "Name": "HomeDefault",
            "HomeType": "HOME",
            "SWF": "sc/scenery.sc",
            "Foreground": "ground",
            "BaseSWF": "sc/area.sc",
        },
        {
            "Name": "Pirate",
            "HomeType": "HOME",
            "SWF": "sc/pirate_dl_opt.sc",
            "Foreground": "ground",
        },
        {"Name": "Capital", "HomeType": "CAPITAL", "SWF": "sc/scenery.sc", "Foreground": "ground"},
    ],
)
TEXTS_EN = _csv(
    ["TID", "EN"], [{"TID": "TID_CANNON", "EN": "Cannon"}, {"TID": "TID_TREE", "EN": "Pine Tree"}]
)
TEXTS_ZH = _csv(["TID", "CNT"], [{"TID": "TID_CANNON", "CNT": "加農炮"}])
WEAPONS = _csv(["Name", "Level", "SWF", "ExportName"], [])
ARCHETYPES = _csv(["Name", "SpecialAbility"], [])
ABILITIES = _csv(["Name", "OverrideSWF", "OverrideExportName", "OverrideExportNameBase"], [])
PACK_TABLES = {
    "obstacles": OBSTACLES,
    "village_backgrounds": BACKGROUNDS,
    "animations": "",
    "weapons": WEAPONS,
    "special_abilities": ABILITIES,
    "seasonal_defense_archetypes": ARCHETYPES,
}
ART_TABLES = {"buildings": BUILDINGS, "traps": TRAPS, **PACK_TABLES}


def test_the_tables_name_each_level_and_carry_the_file_down() -> None:
    items = {
        (item.world, item.kind, item.name): item
        for item in building_art(TEXTS_ZH, TEXTS_EN, ART_TABLES)
    }
    assert set(items) == {
        ("day", "building", "Cannon"),
        ("day", "building", "Hut"),
        ("day", "wall", "Wall"),
        ("night", "building", "BB Cannon"),
        ("day", "trap", "Bomb"),
        ("day", "obstacle", "Pine Tree"),
        ("day", "ground", "HomeDefault"),
        ("day", "ground", "Pirate"),
    }
    cannon = items["day", "building", "Cannon"]
    assert (cannon.en, cannon.zh, cannon.data_id, cannon.footprint) == (
        "Cannon",
        "加農炮",
        1000008,
        (3, 3),
    )
    assert [(level.lvl, level.swf, level.export, level.alt) for level in cannon.levels] == [
        (1, "sc/b.sc", "cannon_1", None),
        (2, "sc/b.sc", "cannon_2", None),
        (3, "sc/b.sc", "cannon_3", None),
        (4, "sc/b.sc", "cannon_4", "cannon_1"),
    ]
    names = {name for _, _, name in items}
    assert "Tutorial Cannon" not in names
    assert "Unused2" not in names
    assert "Old" not in names
    assert items["night", "building", "BB Cannon"].levels[0].export == "cannon_1"
    grounds = [
        item for item in building_art(TEXTS_ZH, TEXTS_EN, ART_TABLES) if item.kind == "ground"
    ]
    assert [(g.name, g.levels[0].swf, g.levels[0].export) for g in grounds] == [
        ("HomeDefault", "sc/scenery.sc", "ground"),
        ("HomeDefault", "sc/area.sc", ""),
        ("Pirate", "sc/pirate_dl_opt.sc", "ground"),
    ]


def _ground_sc() -> bytes:
    return _sc(
        ["", "ground", "lawn"],
        {"ground": 10, "lawn": 11},
        {1: (0, 10.0)},
        {10: ([(1, None, 0)], [[(0, NONE, NONE)]]), 11: ([(1, None, 0)], [[(0, NONE, NONE)]])},
        [],
        [],
        [_carried(_texture(GREEN))],
    )


def _files() -> dict[str, bytes]:
    decos = _sc(
        ["", "deco_a", "tree"],
        {"deco_a": 10, "tree": 11},
        {1: (0, 10.0)},
        {10: ([(1, None, 0)], [[(0, NONE, NONE)]]), 11: ([(1, None, 0)], [[(0, NONE, NONE)]])},
        [],
        [],
        [_named("decos_0.sctx")],
    )
    return {
        "sc/b.sc": _buildings_sc(),
        **_textures(),
        "sc/scenery.sc": _ground_sc(),
        "sc/area.sc": _ground_sc(),
        "sc/decos.sc": decos,
        "sc/decos_0.sctx": _texture(BLUE),
    }


def _tables_folder(root: Path, version: str, buildings: str = BUILDINGS) -> GameDataReport:
    folder = root / "game_data" / version
    (folder / "logic").mkdir(parents=True)
    (folder / "cnt.csv").write_text(TEXTS_ZH, encoding="utf-8")
    (folder / "texts.csv").write_text(TEXTS_EN, encoding="utf-8")
    (folder / "logic" / "buildings.csv").write_text(buildings, encoding="utf-8")
    (folder / "logic" / "traps.csv").write_text(TRAPS, encoding="utf-8")
    return GameDataReport(
        outcome="cached",
        installed=version,
        directory=folder,
        tables=GameEntities(game_version=version, reading=0, halls={}, entities=[]),
    )


def _run(
    tmp_path: Path,
    data: GameDataReport,
    files: dict[str, bytes],
    tables: dict[str, str] | None = None,
) -> BuildingsReport:
    with (
        patch.object(commands, "_attached"),
        patch.object(commands, "game_data", return_value=data),
        patch.object(
            commands,
            "pack_tables",
            # `OBSTACLES` read when called, which a test patches.
            return_value={**PACK_TABLES, "obstacles": OBSTACLES, **(tables or {})},
        ),
        patch.object(
            commands,
            "attachments",
            side_effect=lambda _, wanted: {
                path: blob for path, blob in files.items() if wanted(path)
            },
        ),
    ):
        return commands.buildings(
            BuildingsOptions(folder=tmp_path / "dataset"),
            RunLog(directory=tmp_path / "run").frames,
        )


def _manifest(folder: Path) -> list[ArtImage]:
    data = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    return [ArtImage.model_validate(one) for one in data["images"]]


def test_a_run_writes_each_look_once_in_every_variant_with_its_anchor(tmp_path: Path) -> None:
    report = _run(tmp_path, _tables_folder(tmp_path, "19.32.4"), _files())
    folder = tmp_path / "dataset" / "19.32.4"
    assert (report.outcome, report.folder) == ("collected", folder)
    images = _manifest(folder)
    cannon = [image for image in images if image.name == "Cannon"]
    # Levels 1 and 2 draw alike and are one class. 3 and 4, twice the size,
    # draw alike too, but only 4 has an alternate mode, so each is its own.
    assert sorted({(image.class_id, image.levels) for image in cannon}) == [
        ("Cannon_1-2", (1, 2)),
        ("Cannon_3", (3, 3)),
        ("Cannon_4", (4, 4)),
    ]
    first = [image for image in cannon if image.class_id == "Cannon_1-2"]
    # Sixteen turret directions over the turret's four frames.
    assert [image.variant for image in first] == [f"turret{k:02d}" for k in range(16)]
    fourth = [image.variant for image in cannon if image.class_id == "Cannon_4"]
    assert fourth == [f"turret{k:02d}" for k in range(16)] + [
        f"alt_turret{k:02d}" for k in range(16)
    ]
    # A Hut's levels 1 and 2 are the same size and look different, so two
    # classes; level 3 draws nothing, so 2 and 4 never join across it.
    hut = sorted({(image.class_id, image.levels) for image in images if image.name == "Hut"})
    assert hut == [("Hut_1", (1, 1)), ("Hut_2", (2, 2)), ("Hut_4-5", (4, 5))]
    assert all(image.footprint == (3, 3) and image.anchor == (5, -2) for image in first)
    with Image.open(folder / first[0].file) as picture:
        assert picture.size == (10, 10)
    with Image.open(folder / first[8].file) as picture:
        assert picture.size == (20, 10)
    assert first[0].file == "day/building/Cannon/Cannon_1-2__turret00.png"
    assert (
        json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["tile_units"]
        == commands.TILE_UNITS
    )
    wall = [image for image in images if image.kind == "wall"]
    assert [(image.variant, image.export, image.class_id) for image in wall] == [
        ("post", "wall_1", "Wall_1"),
        ("link1", "wall_1_1", "Wall_1"),
    ]
    kinds = {(image.world, image.kind, image.name) for image in images}
    assert ("night", "building", "BB Cannon") in kinds
    assert ("day", "trap", "Bomb") in kinds
    assert ("day", "obstacle", "Pine Tree") in kinds
    # The decoration file's export no obstacle draws is a decoration; `tree`,
    # which the obstacle draws from another file, is still one here.
    assert {image.name for image in images if image.kind == "decoration"} == {"deco_a", "tree"}
    # The scenery's named layer, and every export of its base file; the
    # downloaded scenery the pack lacks is left out.
    assert sorted(image.class_id for image in images if image.kind == "ground") == [
        "HomeDefault_area_ground_1",
        "HomeDefault_area_lawn_1",
        "HomeDefault_scenery_ground_1",
    ]
    assert report.classes["day/building"] == 6
    assert report.images["day/building"] == 67
    assert report.missing == ["nope"]
    with Image.open(folder / commands.ICON_OVERVIEW) as overview:
        assert overview.width == 2 * 12 + 18 * 76 - 4
    text = commands.buildings_text(report)
    assert "建築 6 種 (67 張)" in text
    assert commands.BUILDINGS_LINES["collected"] in text


def test_a_run_again_replaces_the_folder_and_one_without_the_files_writes_nothing(
    tmp_path: Path,
) -> None:
    data = _tables_folder(tmp_path, "19.32.4")
    _run(tmp_path, data, _files())
    folder = tmp_path / "dataset" / "19.32.4"
    (folder / "stale.png").write_bytes(b"old")
    assert _run(tmp_path, data, _files()).outcome == "collected"
    assert not (folder / "stale.png").exists()
    assert not (folder.parent / "19.32.4.partial").exists()
    behind = data.model_copy(update={"outcome": "fallback", "installed": "19.40.1"})
    assert _run(tmp_path / "behind", behind, _files()).outcome == "stale_tables"
    # A file whose texture the pack lacks cannot draw and counts as absent.
    starved = {
        path: blob
        for path, blob in _files().items()
        if path.startswith("sc/b") and path != "sc/b_1.sctx"
    }
    assert _run(tmp_path / "starved", data, starved).outcome == "no_art"
    assert not (tmp_path / "starved" / "dataset").exists()
    # With the other files whole, the buildings' file is named as not drawn,
    # walls included, rather than ending the run.
    rest = {path: blob for path, blob in _files().items() if path != "sc/b_1.sctx"}
    partial = _run(tmp_path / "partial", data, rest)
    assert partial.outcome == "collected"
    assert {"cannon_1", "wall_1", "tree", "sc/b.sc"} <= set(partial.missing)
    assert not (tmp_path / "partial" / "dataset" / "19.32.4.partial").exists()


def test_the_art_overview_keeps_one_picture_per_class_in_village_and_kind_order(
    tmp_path: Path,
) -> None:
    def image(
        file: str, world: str, kind: str, class_id: str, colour: tuple[int, ...]
    ) -> ArtImage:
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (20, 20), colour).save(tmp_path / file)
        return ArtImage.model_validate({
            "file": file,
            "world": world,
            "kind": kind,
            "name": class_id,
            "en": None,
            "zh": None,
            "data_id": None,
            "class_id": class_id,
            "levels": (1, 1),
            "variant": "base",
            "footprint": None,
            "anchor": (0, 0),
            "export": "x",
        })

    images = [
        image("n/b.png", "night", "building", "B", BLUE),
        image("d/w.png", "day", "wall", "W", GREEN),
        image("d/a1.png", "day", "building", "A", RED),
        image("d/a2.png", "day", "building", "A", BLUE),
    ]
    sheet = drawing.art_overview(tmp_path, images)
    # Three blocks of one row each: day buildings (A once), day walls, night buildings.
    assert sheet.size == (2 * 12 + 18 * 76 - 4, 12 + 3 * (28 + 76 + 12))
    assert sheet.getpixel((48, 12 + 28 + 36)) == RED[:3]
    assert sheet.getpixel((48 + 76, 12 + 28 + 36)) == drawing.OVERVIEW_BACKGROUND
    assert sheet.getpixel((48, 12 + (28 + 76 + 12) + 28 + 36)) == GREEN[:3]


def test_every_outcome_has_a_line_of_its_own() -> None:
    assert set(commands.BUILDINGS_LINES) == set(get_args(BuildingsOutcome))
    lines = list(commands.BUILDINGS_LINES.values())
    assert len(set(lines)) == len(lines)


def test_a_file_that_will_not_read_is_named_and_the_rest_is_written(tmp_path: Path) -> None:
    files = _files()
    files["sc/area.sc"] = b"SC" + files["sc/area.sc"][2:12] + b"not zstd"
    files["sc/decos_0.sctx"] = files["sc/decos_0.sctx"][:20]
    report = _run(tmp_path, _tables_folder(tmp_path, "19.32.4"), files)
    assert report.outcome == "collected"
    # The scenery's base file will not read; the decorations' texture is too
    # short to decode, so what it draws is named too.
    assert {"sc/area.sc", "deco_a", "tree"} <= set(report.missing)
    images = _manifest(tmp_path / "dataset" / "19.32.4")
    assert not any(image.kind == "decoration" for image in images)
    assert any(image.name == "Cannon" for image in images)


def test_two_pictures_filed_under_one_name_end_the_run_naming_both(tmp_path: Path) -> None:
    twins = OBSTACLES.rstrip("\n") + '\n"Pine-Tree","","sc/b.sc","tree","2","2","8000001"\n'
    with (
        patch.object(sys.modules[__name__], "OBSTACLES", twins),
        pytest.raises(commands.ArtCollisionError, match=r"Pine Tree.*Pine-Tree"),
    ):
        _run(tmp_path, _tables_folder(tmp_path, "19.32.4"), _files())


BLACK = (0, 0, 0, 255)


def _tower_files() -> dict[str, bytes]:
    """A tower (a red square) with its first tier (blue) beside it, a weapon mode's export (green), a defender's pose (blue), and a hut whose blue turret stands over a green load, with a `builder_out` layer; and the pads, one green and one a black shadow."""
    towers = _sc(
        [
            "",
            "tower",
            "tower_t1",
            "spell",
            "guard_1",
            "hut",
            "turret",
            "turret_load",
            "builder_out",
        ],
        {"tower": 10, "tower_t1": 11, "spell": 12, "guard_1": 13, "hut": 14},
        {1: (0, 10.0), 2: (1, 4.0), 3: (2, 6.0)},
        {
            10: ([(1, None, 0)], [[(0, NONE, NONE)]]),
            11: ([(2, None, 0)], [[(0, NONE, NONE)]]),
            12: ([(3, None, 0)], [[(0, NONE, NONE)]]),
            13: ([(2, None, 0)], [[(0, NONE, NONE)]]),
            20: ([(2, None, 0)], [[(0, NONE, NONE)], [(0, NONE, NONE)]]),
            21: ([(3, None, 0)], [[(0, NONE, NONE)], []]),
            22: ([(2, None, 0)], [[]]),
            14: (
                [(1, None, 0), (21, "turret_load", 0), (20, "turret", 0), (22, "builder_out", 0)],
                [[(0, NONE, NONE), (1, NONE, NONE), (2, NONE, NONE), (3, NONE, NONE)]],
            ),
        },
        [],
        [],
        [_named("t_0.sctx"), _named("t_1.sctx"), _named("t_2.sctx")],
    )
    pads = _sc(
        ["", "pad", "shade"],
        {"pad": 10, "shade": 11},
        {1: (0, 20.0), 2: (1, 20.0)},
        {10: ([(1, None, 0)], [[(0, NONE, NONE)]]), 11: ([(2, None, 0)], [[(0, NONE, NONE)]])},
        [],
        [],
        [_named("building_bases_0.sctx"), _named("building_bases_1.sctx")],
    )
    return {
        "sc/t.sc": towers,
        "sc/t_0.sctx": _texture(RED),
        "sc/t_1.sctx": _texture(BLUE),
        "sc/t_2.sctx": _texture(GREEN),
        "sc/building_bases.sc": pads,
        "sc/building_bases_0.sctx": _texture(GREEN),
        "sc/building_bases_1.sctx": _texture(BLACK),
    }


TOWERS = _csv(
    [
        "Name",
        "GlobalID",
        "BuildingLevel",
        "BuildingClass",
        "SWF",
        "ExportName",
        "Width",
        "Height",
        "ExportNameBase",
        "DefenderCharacter",
        "DefenderZ",
        "UnlockWeaponMode",
        "SeasonalDefense",
    ],
    [
        {
            "Name": "Tower",
            "BuildingLevel": "1",
            "SWF": "sc/t.sc",
            "ExportName": "tower",
            "Width": "2",
            "Height": "2",
            "ExportNameBase": "pad",
            "DefenderCharacter": "Guard",
            "DefenderZ": "100",
            "UnlockWeaponMode": "TowerFire",
        },
        {"BuildingLevel": "2", "ExportName": "tower"},
        {
            "Name": "Builders Hut",
            "BuildingLevel": "1",
            "SWF": "sc/t.sc",
            "ExportName": "hut",
            "Width": "2",
            "Height": "2",
            "ExportNameBase": "shade",
        },
        {"Name": "Air Sweeper", "BuildingLevel": "1", "SWF": "sc/t.sc", "ExportName": "hut"},
        {
            "Name": "Lookout",
            "BuildingLevel": "1",
            "SWF": "sc/t.sc",
            "ExportName": "tower",
            "ExportNameBase": "nowhere",
            "DefenderCharacter": "Other",
        },
        {
            "Name": "Station",
            "BuildingLevel": "1",
            "SWF": "sc/t.sc",
            "ExportName": "spell",
            "SeasonalDefense": "TRUE",
        },
    ],
)
TOWER_TABLES = {
    "animations": (
        '"Guard",,,,,\n'
        ',"Name","HasDirections","ExportName","Scale","SWF"\n'
        ',"String","boolean","String","int","String"\n'
        ',"walk","TRUE","guard_run","","sc/t.sc"\n'
        ',"idle","TRUE","guard","200","sc/t.sc"\n'
        '"Other",,,,,\n'
        ',"Name","ExportName","SWF"\n'
        ',"String","String","String"\n'
        ',"idle","other","sc/t.sc"\n'
    ),
    "weapons": _csv(
        ["Name", "Level", "SWF", "ExportName"],
        [
            {"Name": "TowerFire", "Level": "1", "SWF": "sc/t.sc", "ExportName": "spell"},
            {"Level": "2", "ExportName": "tower_t1"},
        ],
    ),
    "seasonal_defense_archetypes": _csv(
        ["Name", "SpecialAbility"],
        [
            {"Name": "Spell Thrower", "SpecialAbility": "SDThrower"},
            {"Name": "SlowThrower", "SpecialAbility": "SDSlow"},
        ],
    ),
    "special_abilities": _csv(
        ["Name", "OverrideSWF", "OverrideExportName", "OverrideExportNameBase"],
        [
            {"Name": "SDThrower", "OverrideExportName": "tower", "OverrideExportNameBase": "pad"},
            {"OverrideExportName": "tower_t1"},
            {"Name": "SDSlow", "OverrideExportName": "tower"},
        ],
    ),
}


def test_the_tables_give_a_level_its_pad_its_defender_and_its_other_looks() -> None:
    tables = {**ART_TABLES, "buildings": TOWERS, **TOWER_TABLES}
    items = {item.name: item for item in building_art(TEXTS_ZH, TEXTS_EN, tables)}
    first, second = items["Tower"].levels
    # The pad and the defender, written on level 1, carry down to level 2.
    assert (first.base, second.base) == ("pad", "pad")
    assert second.defender is not None
    assert (second.defender.export, second.defender.scale, second.defender.z) == (
        "guard_1",
        2.0,
        100,
    )
    # A weapon mode unlocked at level 1 is drawn at each level from its own row.
    assert [(mode.name, mode.export) for mode in first.modes] == [("fire", "spell")]
    assert [(mode.name, mode.export) for mode in second.modes] == [("fire", "tower_t1")]
    # Every crafted defence's every level, the station's file standing in for
    # none named, and a defence drawn from an export already taken left out.
    station = items["Station"].levels[0]
    assert [(m.name, m.swf, m.export, m.base) for m in station.modes] == [
        ("spell_thrower_1", "sc/t.sc", "tower", "pad"),
        ("spell_thrower_2", "sc/t.sc", "tower_t1", "pad"),
    ]


def test_a_tower_is_drawn_on_its_pad_with_its_defender_in_each_of_its_looks(
    tmp_path: Path,
) -> None:
    report = _run(
        tmp_path,
        _tables_folder(tmp_path, "19.32.4", buildings=TOWERS),
        _tower_files(),
        TOWER_TABLES,
    )
    assert report.outcome == "collected"
    # A pad the pads' file lacks and a defender whose pose draws nothing are
    # named, and the building is still drawn without them.
    assert {"nowhere", "other"} <= set(report.missing)
    folder = tmp_path / "dataset" / "19.32.4"
    images = {(image.class_id, image.variant): image for image in _manifest(folder)}
    assert ("Lookout_1", "base") in images

    def picture(class_id: str, variant: str) -> Image.Image:
        return Image.open(folder / images[class_id, variant].file).convert("RGBA")

    # Levels 1 and 2 share their export and stay one class, with the first
    # tier beside it and the weapon mode drawing its own export.
    assert sorted(variant for class_id, variant in images if class_id == "Tower_1-2") == [
        "base",
        "fire_base",
        "tier1_base",
    ]
    tower = picture("Tower_1-2", "base")
    # The green pad, the red tower over it from the origin, and the guard at
    # twice its size where its feet stand: the 2x2 footprint's centre, one
    # tile down, raised by its height of one tile.
    assert tower.size == (20, 20)
    assert images["Tower_1-2", "base"].anchor == (0, 0)
    assert (tower.getpixel((2, 2)), tower.getpixel((9, 9)), tower.getpixel((15, 15))) == (
        BLUE,
        RED,
        GREEN,
    )
    # The other looks stand on the pad without the defender.
    assert picture("Tower_1-2", "fire_base").getpixel((2, 2)) == GREEN
    assert picture("Tower_1-2", "tier1_base").getpixel((8, 8)) == GREEN
    # A shadow of a pad is left to the renderer; the turret's load is drawn on
    # its first frame, and `builder_out` leaves the turret off and the load on.
    hut = picture("Builders_Hut_1", "turret00")
    assert (hut.size, hut.getpixel((2, 2)), hut.getpixel((5, 5)), hut.getpixel((8, 8))) == (
        (10, 10),
        BLUE,
        GREEN,
        RED,
    )
    assert picture("Builders_Hut_1", "builder_out").getpixel((2, 2)) == GREEN
    # The Air Sweeper's load rests spent, on its last frame, where it draws nothing.
    assert picture("Air_Sweeper_1", "turret00").getpixel((5, 5)) == RED
    assert sorted(variant for class_id, variant in images if class_id == "Station_1") == [
        "base",
        "spell_thrower_1_base",
        "spell_thrower_2_base",
    ]
