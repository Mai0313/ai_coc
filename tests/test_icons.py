"""`ai_coc dataset icons`: reading SC version 6 sprite files, choosing the battle cards out of the tables, and writing a version's folder.

No game file is committed: every SC file and texture here is built by `_movie`
and `_texture` out of a hand-written FlatBuffers layout and constant-colour
ASTC blocks, in the shape `parsers/sc.py` reads.
"""

from __future__ import annotations

import json
import struct
from typing import Any, get_args
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image
import pytest
import zstandard

from ai_coc import drawing, commands
from ai_coc.models import (
    RunLog,
    IconFile,
    IconsReport,
    GameEntities,
    IconsOptions,
    IconsOutcome,
    GameDataReport,
)
from ai_coc.parsers import sc
from ai_coc.adapters import gamedata as adapter
from ai_coc.parsers.gamedata import card_icons

# A FlatBuffers value as `_layout` writes it: a table is a list of fields
# (None for an absent one), each ("u32", n), ("u16x2", a, b) or a child.
Spec = tuple[Any, ...]
SCALARS = {"u32": "<I", "u16x2": "<HH"}


def _align(buf: bytearray) -> int:
    buf.extend(bytes(-len(buf) % 4))
    return len(buf)


def _table(buf: bytearray, fields: list[Spec | None]) -> int:
    """A table: its vtable, then a 4-byte slot per field, then each child after it, so every offset points forward."""
    vtable = _align(buf)
    buf.extend(struct.pack("<HH", 4 + 2 * len(fields), 4 + 4 * len(fields)))
    buf.extend(
        struct.pack(
            f"<{len(fields)}H", *(0 if f is None else 4 + 4 * k for k, f in enumerate(fields))
        )
    )
    at = _align(buf)
    buf.extend(struct.pack("<i", at - vtable))
    children = []
    for field in fields:
        scalar = field is not None and field[0] in SCALARS
        if field is not None and not scalar:
            children.append((len(buf), field))
        buf.extend(struct.pack(SCALARS[field[0]], *field[1:]) if scalar and field else bytes(4))
    for slot, child in children:
        struct.pack_into("<I", buf, slot, _put(buf, child) - slot)
    return at


def _string(buf: bytearray, text: str) -> int:
    at = _align(buf)
    buf.extend(struct.pack("<I", len(text)) + text.encode() + b"\0")
    return at


def _put(buf: bytearray, child: Spec) -> int:
    """A child: a ("table", fields), a ("raw", (count, bytes)) vector, or a vector of ("strings", [...]) or ("tables", [fields, ...])."""
    kind, value = child
    if kind == "table":
        return _table(buf, value)
    at = _align(buf)
    if kind == "raw":
        buf.extend(struct.pack("<I", value[0]) + value[1])
        return at
    buf.extend(struct.pack("<I", len(value)) + bytes(4 * len(value)))
    for k, item in enumerate(value):
        slot = at + 4 + 4 * k
        target = _string(buf, item) if kind == "strings" else _table(buf, item)
        struct.pack_into("<I", buf, slot, target - slot)
    return at


def _layout(root: list[Spec | None], identifier: bytes = b"") -> bytes:
    """A FlatBuffers buffer: its root offset, an optional file identifier, and the root table."""
    buf = bytearray(4) + identifier
    struct.pack_into("<I", buf, 0, _table(buf, root))
    return bytes(buf)


def _u16s(values: list[int]) -> Spec:
    return ("raw", (len(values), struct.pack(f"<{len(values)}H", *values)))


def _quad(size: float, u: tuple[int, int], v: tuple[int, int]) -> list[float | int]:
    """A square's four strip points: (x, y, u, v), x and y from 0 to `size`."""
    return [
        *(0.0, 0.0, u[0], v[0]),
        *(0.0, size, u[0], v[1]),
        *(size, 0.0, u[1], v[0]),
        *(size, size, u[1], v[1]),
    ]


IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _movie(textures: int = 2) -> bytes:
    """An SC version 6 file with three exports.

    `icon_red` is a clip placing shape 1 (a 10x10 square of texture 0) at twice
    its size, 5 px right and 3 px down, and beside it a 100-frame clip drawing
    shape 4 (texture 1), the kind of runtime bar the renderer leaves out.
    `icon_hero` is a clip of shape 1 as it is and `icon_hero_ability1` of shape
    4 as it is.
    """
    points = struct.pack("<ffHHffHHffHHffHH", *_quad(10, (0, 65535), (0, 65535)))
    points += struct.pack("<ffHHffHHffHHffHH", *_quad(10, (0, 65535), (0, 65535)))
    # The elements: icon_red's frame (shape under matrix 0, bar unplaced), the
    # bar's frames, and the two single-element clips.
    elements = [0, 0, 0xFFFF, 1, 0xFFFF, 0xFFFF] + [0, 0xFFFF, 0xFFFF] + [0, 0xFFFF, 0xFFFF] * 2
    matrices = struct.pack("<6f", 2.0, 0.0, 0.0, 2.0, 5.0, 3.0)
    strings = ["", "icon_red", "icon_hero", "icon_hero_ability1"]
    resources: list[Spec | None] = [
        ("strings", strings),
        None,
        None,
        None,
        _u16s(elements),
        ("raw", (len(points), points)),
        ("tables", [[("raw", (1, matrices))]]),
    ]
    exports: list[Spec | None] = [_u16s([2, 5, 6]), ("raw", (3, struct.pack("<3I", 1, 2, 3)))]

    def shape(id_: int, texture: int, first: int) -> list[Spec | None]:
        return [("u32", id_), ("raw", (1, struct.pack("<4I", 0, texture, 4, first)))]

    def clip(id_: int, children: list[int], frames: list[int], first: int) -> list[Spec | None]:
        return [
            ("u32", id_),
            None,
            None,
            None,
            None,
            _u16s(children),
            None,
            None,
            ("raw", (len(frames), b"".join(struct.pack("<II", n, 0) for n in frames))),
            ("u32", first),
        ]

    chunks = [
        _layout(resources),
        _layout(exports),
        _layout([]),
        _layout([("tables", [shape(1, 0, 0), shape(4, 1, 4)])]),
        _layout([
            (
                "tables",
                [
                    clip(2, [1, 3], [2], 0),
                    clip(3, [4], [1] * 100, 6),
                    clip(5, [1], [1], 9),
                    clip(6, [4], [1], 12),
                ],
            )
        ]),
        _layout([]),
        _layout([("tables", [[] for _ in range(textures)])]),
    ]
    body = b"".join(struct.pack("<I", len(chunk)) + chunk for chunk in chunks)
    header = b"header"
    return (
        b"SC"
        + struct.pack("<I", 6)
        + bytes(2)
        + struct.pack("<I", len(header))
        + header
        + zstandard.ZstdCompressor().compress(body)
    )


def _texture(rgba: tuple[int, int, int, int], side: int = 8) -> bytes:
    """An `.sctx` texture, `side` px square, of one colour: ASTC 4x4 void-extent blocks, the pixels last."""
    block = bytes((0xFC, 0xFD, *(0xFF,) * 6)) + struct.pack("<4H", *(c * 257 for c in rgba))
    pixels = block * ((side // 4) ** 2)
    table = _layout(
        [None, ("u32", 204), ("u16x2", side, side), None, None, None, None, ("u32", len(pixels))],
        b"SCTX",
    )
    # The file opens with a u32 ahead of the buffer, which puts the identifier at byte 8.
    return struct.pack("<I", len(table)) + table + pixels


RED, BLUE = (255, 0, 0, 255), (0, 0, 255, 255)


def _drawn() -> tuple[Any, Any]:
    movie = sc.read_movie(_movie())
    textures = [sc.read_texture(_texture(RED)), sc.read_texture(_texture(BLUE))]
    return movie, textures.__getitem__


def test_a_texture_reads_at_its_size_in_its_colour() -> None:
    texture = sc.read_texture(_texture(RED, side=12))
    assert texture.size == (12, 12)
    assert texture.convert("RGBA").getpixel((6, 6)) == RED


def test_an_export_draws_its_clip_with_the_matrix_it_is_placed_by() -> None:
    movie, texture = _drawn()
    assert movie.exports == {"icon_red": 2, "icon_hero": 5, "icon_hero_ability1": 6}
    assert movie.textures == 2
    picture = sc.render(movie, "icon_red", texture)
    assert picture is not None
    # The square is 10 px drawn twice its size; the 100-frame bar beside it,
    # blue, is not drawn at all.
    assert picture.size == (20, 20)
    assert {picture.getpixel((x, y)) for x in range(20) for y in range(20)} == {RED}


def test_each_export_draws_only_its_own_children() -> None:
    movie, texture = _drawn()
    hero, ability = (
        sc.render(movie, name, texture) for name in ("icon_hero", "icon_hero_ability1")
    )
    assert hero is not None
    assert ability is not None
    assert (hero.size, hero.getpixel((5, 5))) == ((10, 10), RED)
    assert (ability.size, ability.getpixel((5, 5))) == ((10, 10), BLUE)


def test_a_file_of_another_version_or_kind_is_refused() -> None:
    blob = _movie()
    with pytest.raises(sc.ScError):
        sc.read_movie(blob[:2] + struct.pack("<I", 5) + blob[6:])
    with pytest.raises(sc.ScError):
        sc.read_movie(b"XX" + blob[2:])
    with pytest.raises(sc.ScError):
        sc.read_texture(_texture(RED)[:8] + b"XXXX" + _texture(RED)[12:])


def _csv(header: list[str], rows: list[dict[str, str]]) -> str:
    lines = [header, ["String"] * len(header)] + [
        [row.get(column, "") for column in header] for row in rows
    ]
    return "\n".join(",".join(f'"{cell}"' for cell in line) for line in lines) + "\n"


CHARACTER_COLUMNS = [
    "Name",
    "GlobalID",
    "TID",
    "IconSWF",
    "IconExportName",
    "VillageType",
    "DisableProduction",
    "Deprecated",
    "IsSecondaryTroop",
    "ProductionBuilding",
    "EnabledByCalendar",
    "EnabledBySuperLicence",
]


def _unit(name: str, gid: int, export: str, **cells: str) -> dict[str, str]:
    return {
        "Name": name,
        "GlobalID": str(gid),
        "TID": f"TID_{gid}",
        "IconSWF": "sc/ui.sc",
        "IconExportName": export,
        **cells,
    }


CHARACTERS = _csv(
    CHARACTER_COLUMNS,
    [
        _unit("Barbarian", 4000000, "icon_red", ProductionBuilding="Barracks"),
        _unit("Barcher Squad", 4000195, "icon_squad", ProductionBuilding="Squad Barracks"),
        _unit(
            "Ice Wizard",
            4000030,
            "icon_ice",
            ProductionBuilding="Barracks",
            EnabledByCalendar="TRUE",
        ),
        _unit(
            "Super Barbarian",
            4000026,
            "icon_super",
            ProductionBuilding="Barracks",
            EnabledBySuperLicence="TRUE",
        ),
        _unit("Wall Wrecker", 4000051, "icon_ram", ProductionBuilding="Siege Workshop"),
        _unit("Golemite", 4000013, "icon_golem", IsSecondaryTroop="TRUE"),
        _unit("Tutorial Goblin", 4000099, "icon_goblin", DisableProduction="TRUE"),
        _unit("Old", 4000098, "icon_old", Deprecated="TRUE"),
        _unit("Event Barbarian", 4000097, "icon_red", EnabledByCalendar="TRUE"),
        _unit("Ghost", 4000096, "icon_ghost", IconSWF="sc/other.sc"),
        _unit("BB Raged Barbarian", 4000031, "icon_raged", VillageType="1"),
    ],
)
SPELLS = _csv(
    CHARACTER_COLUMNS,
    [
        _unit("Rage", 26000002, "icon_spell_rage", ProductionBuilding="Spell Factory"),
        _unit("Debris Explosion 2", 26000095, "icon_unit_b", EnabledByCalendar="TRUE"),
        _unit("Birthday2017", 26000022, "icon_spell_birthday", EnabledByCalendar="TRUE"),
    ],
)
HEROES = _csv(
    ["Name", "TID", "IconSWF", "IconExportName", "AbilityIcon", "VillageType"],
    [
        {
            "Name": "Barbarian King",
            "TID": "TID_KING",
            "IconSWF": "sc/ui.sc",
            "IconExportName": "icon_hero",
            "AbilityIcon": "icon_hero_ability1",
        },
        {
            "Name": "BB Battle Machine",
            "TID": "TID_MACHINE",
            "IconSWF": "sc/ui.sc",
            "IconExportName": "icon_machine",
            "VillageType": "1",
        },
    ],
)
TEXTS_EN = _csv(
    ["TID", "EN"],
    [
        {"TID": "TID_4000000", "EN": "Barbarian"},
        {"TID": "TID_KING", "EN": "Barbarian King"},
        {"TID": "TID_MACHINE", "EN": "Battle Machine"},
    ],
)
TEXTS_ZH = _csv(
    ["TID", "CNT"],
    [{"TID": "TID_4000000", "CNT": "野蠻人"}, {"TID": "TID_KING", "CNT": "野蠻人之王"}],
)
TABLES = {"characters": CHARACTERS, "spells": SPELLS, "heroes": HEROES}


def test_the_cards_are_sorted_by_the_tables_own_fields() -> None:
    icons = {icon.name: icon for icon in card_icons(TEXTS_ZH, TEXTS_EN, TABLES)}
    assert {name: (icon.world, icon.kind) for name, icon in icons.items()} == {
        "Barbarian": ("day", "troops"),
        # A squad trains in its own barracks and is an everyday troop.
        "Barcher Squad": ("day", "troops"),
        "Ice Wizard": ("day", "event"),
        "Super Barbarian": ("day", "super_troops"),
        "Wall Wrecker": ("day", "siege_machines"),
        "BB Raged Barbarian": ("night", "troops"),
        "Rage": ("day", "spells"),
        "Birthday2017": ("day", "event"),
        "Barbarian King": ("day", "heroes"),
        "BB Battle Machine": ("night", "heroes"),
    }
    king, barbarian = icons["Barbarian King"], icons["Barbarian"]
    assert (king.en, king.zh, king.ability, king.data_id) == (
        "Barbarian King",
        "野蠻人之王",
        "icon_hero_ability1",
        28_000_000,
    )
    assert (barbarian.en, barbarian.zh, barbarian.data_id) == ("Barbarian", "野蠻人", 4000000)
    assert icons["BB Battle Machine"].data_id == 28_000_001
    assert icons["Wall Wrecker"].en is None


PM_PATH = "package:/data/app/base.apk\npackage:/data/app/split_install_time_asset_pack.apk\n"


def _attachment(path: str, body: bytes) -> bytes:
    name = f"source_assets:/{path}".encode()
    header = 12 + len(name) + 4
    return struct.pack("<III", 1, header, len(name)) + name + bytes(4) + body


def test_the_sprite_files_are_found_by_the_path_in_their_own_header() -> None:
    members = {
        "assets/base-attachments/aa.scattachment": _attachment("sc/ui.sc", b"movie"),
        "assets/base-attachments/bb.scattachment": _attachment("sc/ui_0.sctx", b"texture"),
        "assets/base-attachments/cc.scattachment": _attachment("sfx/boom.ogg", b"sound"),
    }
    listing = "".join(f"{member} {blob[:96].hex()}\n" for member, blob in members.items())
    adb = MagicMock()
    adb.shell.side_effect = lambda command, **_: (
        PM_PATH if isinstance(command, list) else listing + "unzip: oops\n"
    )
    adb.shell_bytes.side_effect = lambda command, **_: members[command[-1]]
    found = adapter.attachments(adb, lambda path: path.startswith("sc/"))
    assert found == {"sc/ui.sc": b"movie", "sc/ui_0.sctx": b"texture"}
    assert all("cc.scattachment" not in str(call) for call in adb.shell_bytes.call_args_list)


def _tables_folder(root: Path, version: str) -> GameDataReport:
    folder = root / "game_data" / version
    (folder / "logic").mkdir(parents=True)
    (folder / "cnt.csv").write_text(TEXTS_ZH, encoding="utf-8")
    (folder / "texts.csv").write_text(TEXTS_EN, encoding="utf-8")
    for table, text in TABLES.items():
        (folder / "logic" / f"{table}.csv").write_text(text, encoding="utf-8")
    return GameDataReport(
        outcome="cached",
        installed=version,
        directory=folder,
        tables=GameEntities(game_version=version, reading=0, halls={}, entities=[]),
    )


def _run(
    tmp_path: Path, data: GameDataReport, files: dict[str, bytes], folder: Path | None = None
) -> IconsReport:
    with (
        patch.object(commands, "_attached"),
        patch.object(commands, "game_data", return_value=data),
        patch.object(commands, "attachments", return_value=files),
    ):
        return commands.icons(
            IconsOptions(folder=folder), RunLog(directory=tmp_path / "run").frames
        )


def test_a_run_writes_the_version_folder_with_its_manifest_and_replaces_it_when_run_again(
    tmp_path: Path,
) -> None:
    data = _tables_folder(tmp_path, "19.32.4")
    files = {"sc/ui.sc": _movie(), "sc/ui_0.sctx": _texture(RED), "sc/ui_1.sctx": _texture(BLUE)}
    report = _run(tmp_path, data, files)
    folder = commands.ICONS_DATASET / "19.32.4"
    assert (report.outcome, report.folder, report.game_version) == ("collected", folder, "19.32.4")
    assert report.counts == {"day/troops": 1, "day/heroes": 2}
    # Every card whose export this file lacks is named, not skipped quietly.
    assert "icon_machine" in report.missing
    assert "icon_spell_rage" in report.missing
    with Image.open(folder / "day" / "troops" / "Barbarian.png") as picture:
        assert (picture.size, picture.getpixel((10, 10))) == ((20, 20), RED)
    with Image.open(folder / "day" / "heroes" / "Barbarian_King_ability.png") as picture:
        assert picture.getpixel((5, 5)) == BLUE
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["game_version"] == "19.32.4"
    king = next(one for one in manifest["icons"] if one["file"] == "day/heroes/Barbarian_King.png")
    assert (
        king["world"],
        king["kind"],
        king["zh"],
        king["data_id"],
        king["export"],
        king["ability"],
    ) == ("day", "heroes", "野蠻人之王", 28_000_000, "icon_hero", False)
    ability = next(one for one in manifest["icons"] if one["ability"])
    assert (ability["file"], ability["export"]) == (
        "day/heroes/Barbarian_King_ability.png",
        "icon_hero_ability1",
    )
    with Image.open(folder / commands.ICON_OVERVIEW) as overview:
        assert overview.width == 2 * 12 + 18 * 76 - 4
    assert commands.ICON_OVERVIEW in commands.icons_text(report)
    (folder / "stale.png").write_bytes(b"old")
    again = _run(tmp_path, data, files)
    assert again.outcome == "collected"
    assert not (folder / "stale.png").exists()
    assert not (folder.parent / "19.32.4.partial").exists()


def test_a_run_writes_where_it_is_told(tmp_path: Path) -> None:
    data = _tables_folder(tmp_path, "19.32.4")
    files = {"sc/ui.sc": _movie(), "sc/ui_0.sctx": _texture(RED), "sc/ui_1.sctx": _texture(BLUE)}
    assert _run(tmp_path, data, files, tmp_path / "mine").folder == tmp_path / "mine" / "19.32.4"


def test_nothing_is_written_without_the_installed_versions_tables_or_its_files(
    tmp_path: Path,
) -> None:
    data = _tables_folder(tmp_path, "19.32.4")
    behind = data.model_copy(update={"outcome": "fallback", "installed": "19.40.1"})
    assert _run(tmp_path, behind, {}).outcome == "stale_tables"
    assert _run(tmp_path, data, {}).outcome == "no_icons"
    # The file draws from two textures; one missing is no set to draw from.
    assert (
        _run(tmp_path, data, {"sc/ui.sc": _movie(), "sc/ui_0.sctx": _texture(RED)}).outcome
        == "no_icons"
    )
    # The tables naming no icon this file draws is the game's change, not the folder's.
    blank = _tables_folder(tmp_path / "blank", "19.32.4")
    for table in TABLES:
        path = blank.directory / "logic" / f"{table}.csv"
        path.write_text(
            path.read_text(encoding="utf-8").replace("sc/ui.sc", "sc/x.sc"), encoding="utf-8"
        )
    files = {"sc/ui.sc": _movie(), "sc/ui_0.sctx": _texture(RED), "sc/ui_1.sctx": _texture(BLUE)}
    assert _run(tmp_path, blank, files).outcome == "no_icons"
    assert not commands.ICONS_DATASET.exists()


def test_a_new_folder_that_cannot_take_the_old_ones_place_leaves_the_old_one_whole(
    tmp_path: Path,
) -> None:
    data = _tables_folder(tmp_path, "19.32.4")
    files = {"sc/ui.sc": _movie(), "sc/ui_0.sctx": _texture(RED), "sc/ui_1.sctx": _texture(BLUE)}
    _run(tmp_path, data, files)
    folder = commands.ICONS_DATASET / "19.32.4"
    (folder / "kept.png").write_bytes(b"old")
    real = Path.rename

    def refused(self: Path, target: Path) -> Path:
        if self.name.endswith(".partial"):
            raise PermissionError("held open")
        return real(self, target)

    with patch.object(Path, "rename", refused):
        assert _run(tmp_path, data, files).outcome == "unwritable"
    assert (folder / "kept.png").read_bytes() == b"old"
    assert (folder / "manifest.json").exists()


def _icon(folder: Path, file: str, size: tuple[int, int], colour: tuple[int, ...]) -> IconFile:
    (folder / file).parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, colour).save(folder / file)
    world, kind, _ = file.split("/")
    return IconFile.model_validate({
        "file": file,
        "world": world,
        "kind": kind,
        "ability": False,
        "name": file,
        "en": None,
        "zh": None,
        "data_id": 0,
        "export": "icon",
    })


def test_the_overview_puts_the_heroes_first_and_wraps_each_block_at_eighteen(
    tmp_path: Path,
) -> None:
    troops = [_icon(tmp_path, f"day/troops/{n}.png", (20, 20), RED) for n in range(19)]
    hero = _icon(tmp_path, "day/heroes/King.png", (40, 20), BLUE)
    sheet = drawing.icon_overview(tmp_path, [*troops, hero])
    # Margin 12, a 28 px header, 72 px cells 4 apart: one block of one row, then one of two.
    assert sheet.size == (2 * 12 + 18 * 76 - 4, 12 + (28 + 76 + 12) + (28 + 2 * 76 + 12))
    hero_cell = (12, 12 + 28)
    # The hero, wider than tall, is scaled to the cell's width with the grey above and below it.
    assert sheet.getpixel((hero_cell[0] + 36, hero_cell[1] + 36)) == BLUE[:3]
    assert sheet.getpixel((hero_cell[0] + 36, hero_cell[1] + 5)) == drawing.OVERVIEW_TILE
    troops_top = 12 + 28 + 76 + 12 + 28
    assert sheet.getpixel((48, troops_top + 36)) == RED[:3]
    assert sheet.getpixel((48 + 17 * 76, troops_top + 36)) == RED[:3]
    assert sheet.getpixel((48, troops_top + 76 + 36)) == RED[:3]
    assert sheet.getpixel((48 + 76, troops_top + 76 + 36)) == drawing.OVERVIEW_BACKGROUND


def test_every_outcome_has_a_line_of_its_own() -> None:
    assert set(commands.ICONS_LINES) == set(get_args(IconsOutcome))
    lines = list(commands.ICONS_LINES.values())
    assert len(set(lines)) == len(lines)


def test_the_answer_counts_each_village_and_kind_and_names_what_did_not_draw(
    tmp_path: Path,
) -> None:
    text = commands.icons_text(
        IconsReport(
            outcome="collected",
            game_version="19.32.4",
            folder=tmp_path,
            counts={"day/troops": 44, "day/heroes": 12, "night/troops": 12},
            missing=["icon_machine"],
        )
    )
    first, day, night, overview, missing, why = text.splitlines()
    assert str(tmp_path / commands.ICON_OVERVIEW) in overview
    assert "68 張" in first
    assert "19.32.4" in first
    assert "部隊 44" in day
    assert "英雄 12" in day
    assert night.startswith("夜世界")
    assert "部隊 12" in night
    assert "icon_machine" in missing
    assert why == commands.ICONS_LINES["collected"]
