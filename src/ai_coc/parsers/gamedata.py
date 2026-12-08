"""The game's own data tables: decoding them as the game ships them, and reading them into entities.

Pure, like every parser: bytes and CSV text in, models out. Taking them off the
emulator and keeping them per game version is `adapters/gamedata.py`'s.
"""

from __future__ import annotations

import io
import re
import csv
import lzma
from typing import TYPE_CHECKING

from ai_coc.models import (
    ArtItem,
    ArtMode,
    ArtLevel,
    ArtLooks,
    CardIcon,
    GameLevel,
    BubbleSpec,
    GameEntity,
    ArtDefender,
    GameEntities,
    GameTableSpec,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ai_coc.models import (
        Hall,
        World,
        ArtKind,
        ArtTable,
        IconKind,
        GameTable,
        BubbleKind,
        BubbleWorld,
        UpgradeRole,
    )

# A logic table opens with `Sig:` and a 64-byte signature ahead of its data;
# the localization tables have neither.
SIGNATURE = b"Sig:"
SIGNATURE_SIZE = len(SIGNATURE) + 64
# Supercell's LZMA header is the 5 property bytes and a 4-byte uncompressed
# size, where the `.lzma` format `lzma` reads wants that size in 8 bytes. The
# stream carries no end marker (18.647.5), so the size is what ends it.
SHORT_HEADER = 9
# What a zstd stream opens with. Supercell has shipped other games' tables this
# way, and 18.647.5 ships none. Reading one needs Python 3.14's
# `compression.zstd` or a dependency; until a version needs it, the error says
# so and `game_data` keeps the last version it could read.
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"

# How each logic table is read. Every value here was checked on 18.647.5
# against the community `data_id` names and the account's own export: every
# level the export holds falls inside its entity's levels, and every entity in
# a `...2` section is a `BB ` one. The one disagreement is the helpers' third
# row, Alchemist by position where the community table says Prospector; the
# position is what the game numbers rows by in a table with no `GlobalID`, and
# it has not been settled in the game. Requirements stay on the row they are
# written on in every table: a row's requirement is for having that row's
# level, so Royal Champion's 26th row asks town hall 14 where its 25th, which
# carries the price of 26, asks 13.
TABLES = (
    GameTableSpec(
        table="buildings",
        level="BuildingLevel",
        cost="BuildCost",
        resource="BuildResource",
        time="BuildTime",
        buys_own_level=True,
        needs={"TownHallLevel": "town_hall"},
        upgradable="AmountCanBeUpgraded",
    ),
    GameTableSpec(
        table="traps",
        level="Level",
        cost="BuildCost",
        resource="BuildResource",
        time="BuildTime",
        buys_own_level=True,
        needs={"TownHallLevel": "town_hall"},
    ),
    GameTableSpec(
        table="characters",
        level="VisualLevel",
        cost="UpgradeCost",
        resource="UpgradeResource",
        time="UpgradeTime",
        needs={"LaboratoryLevel": "laboratory"},
        unlock="BarrackLevel",
        untrained=(
            "DisableProduction",
            "Deprecated",
            "EnabledByCalendar",
            "EnabledBySuperLicence",
        ),
    ),
    GameTableSpec(
        table="spells",
        level="Level",
        cost="UpgradeCost",
        resource="UpgradeResource",
        time="UpgradeTime",
        needs={"LaboratoryLevel": "laboratory"},
        unlock="SpellForgeLevel",
        untrained=("DisableProduction", "EnabledByCalendar"),
    ),
    GameTableSpec(
        table="heroes",
        prefix=28,
        level="VisualLevel",
        cost="UpgradeCost",
        resource="UpgradeResource",
        time="UpgradeTime",
        needs={"RequiredTownHallLevel": "town_hall", "RequiredHeroTavernLevel": "hero_hall"},
    ),
    GameTableSpec(
        table="pets",
        prefix=73,
        level="TroopLevel",
        cost="UpgradeCost",
        resource="UpgradeResource",
        time="UpgradeTime",
        # The pet house, under the laboratory's column name.
        needs={"LaboratoryLevel": "pet_house"},
    ),
    GameTableSpec(
        table="character_items",
        prefix=90,
        level="Level",
        cost="UpgradeCosts",
        resource="UpgradeResources",
        needs={"RequiredBlacksmithLevel": "blacksmith"},
    ),
    # The helpers write no level, one row per level, and a gem `Cost` on every
    # row including the first, so which level that buys is not known and it is
    # left out. A helper adds its level's `BoostMultiplier` to whatever rate the
    # job it works on runs at: measured 2026-11-12 over two exports 357 s apart,
    # the Builder's Apprentice at 8 took a builder potion's 10 to 18 and the Lab
    # Assistant at 12 a lab potion's 24 to 36.
    GameTableSpec(
        table="villager_apprentices",
        prefix=93,
        needs={"RequiredTownHallLevel": "town_hall"},
        boost="BoostMultiplier",
        speeds="Type",
    ),
    # Some guardians write their level on the first row only. Their prices are
    # `upgrade_data`'s (`UPGRADE_DATA`).
    GameTableSpec(table="guardians", prefix=107, level="Level", upgrades="UpgradeData"),
)
# The prices a table that writes none names a group of (`GameTableSpec.upgrades`),
# read here as each row writes them. The row of level L buys L+1 and carries the
# town hall that level asks: on 19.32.4 the Smasher's 5th row asks 19, and its
# 6th level is the one `guardians` previews as `GuardianSmasherTH19`.
UPGRADE_DATA = GameTableSpec(
    table="upgrade_data",
    level="UpgradeLevel",
    cost="UpgradeCost",
    resource="UpgradeResource",
    time="UpgradeTime",
    buys_own_level=True,
    needs={"RequiredTownHallLevel": "town_hall"},
)

# A builder base entity has `VillageType` 1 or an internal name starting with
# `BB `. Either alone misses some on 18.647.5: every `BB ` entity has the 1,
# and so do seven that are not named so (`AirTrap2`, paid in builder gold, and
# six builder base troops' abilities), while the tables with no `VillageType`
# column hold no builder base entity.
NIGHT_PREFIX = "BB "
NIGHT_VILLAGE = "1"
# What a builder base entity's requirement columns name instead.
NIGHT_HALLS: dict[Hall, Hall] = {"town_hall": "builder_hall", "laboratory": "star_laboratory"}
# The internal building names `GameEntities.halls` is resolved through.
HALL_NAMES: dict[Hall, str] = {
    "town_hall": "Town Hall",
    "laboratory": "Laboratory",
    "hero_hall": "Hero Hall",
    "pet_house": "Pet House",
    "blacksmith": "Blacksmith",
    "builder_hall": "BB Builder Hall",
    "star_laboratory": "BB Star Laboratory",
    "barracks": "Barracks",
    "dark_barracks": "Dark Barracks",
    "siege_workshop": "Siege Workshop",
    "spell_factory": "Spell Factory",
    "dark_spell_factory": "Dark Spell Factory",
    "builder_barracks": "BB Barracks",
    # 19.32.4's, which trains the squads.
    "squad_barracks": "Squad Barracks",
}
# The column naming the building that trains a troop, siege machine or spell,
# by the internal name `HALL_NAMES` gives. Its level in the table's `unlock`
# column, written on the first row only, is what unlocks the entity's first
# level, which is unlocked rather than researched: that row's laboratory cell
# gates nothing (the Barbarian's asks laboratory 1, which needs town hall 3,
# while the barracks that trains it stands from town hall 1). Checked on
# 18.647.5 against the account's export of 2026-11-11: every troop, siege
# machine and spell it holds stands at or past its building's level, and the
# two builder base troops it lacks ask a Builder Barracks past its 10. A row
# flagged `untrained` is not unlocked by the building it writes: one that
# cannot be trained, an event's (its calendar), or a super troop (its licence,
# which these tables do not hold, asks for its base troop's level, and its
# `BarrackLevel` is that troop's).
TRAINED_IN = "ProductionBuilding"
# The game's resource names as `GameLevel.cost` spells them; the builder base's
# `Gold2` and `Elixir2` are its own gold and elixir.
RESOURCES = {
    "Gold": "gold",
    "Gold2": "gold",
    "Elixir": "elixir",
    "Elixir2": "elixir",
    "DarkElixir": "dark",
    "Diamonds": "gems",
    "CommonOre": "shiny_ore",
    "RareOre": "glowy_ore",
    "EpicOre": "starry_ore",
}
# Each unit as a time column ends in it, by letter or, in `upgrade_data`, by word.
TIME_UNITS = (
    ("D", "Days", 86_400),
    ("H", "Hours", 3_600),
    ("M", "Minutes", 60),
    ("S", "Seconds", 1),
)
# The slot each helper `Type` speeds up. The Alchemist and the Prospector
# convert resources and speed nothing.
SPEEDS: dict[str, UpgradeRole] = {"BUILDER": "builder", "RESEARCHER": "lab"}
# Which reading of the tables `build` does. A kept `entities.json` written by
# another is read again from the emulator rather than used, so raise this with
# any change to what `build` writes from the same tables, a value as much as
# the shape.
READING = 5
# A table with no `GlobalID` numbers its entities from its class times this.
CLASS_SIZE = 1_000_000
# What `card_icons` reads: the tables whose rows a battle card shows, the
# sprite file every one of their icons sits in on 19.32.4, and the flags that
# keep a row off the battlefield. A squad trains in its own barracks and is an
# ordinary troop, while an event's troop carries the calendar flag; a super
# troop carries the licence flag and a siege machine names its workshop.
ICON_TABLES: tuple[GameTable, ...] = ("characters", "spells", "heroes")
ICON_SWF = "sc/ui.sc"
FIELDED_NOT = ("DisableProduction", "Deprecated", "IsSecondaryTroop")
SPELL_ICON = "icon_spell_"
SQUAD_BARRACKS = "Squad Barracks"
SIEGE_WORKSHOP = "Siege Workshop"

Row = dict[str, str]


class GameDataError(ValueError):
    """The game's files are not what this reader knows how to read."""


def decode(blob: bytes) -> bytes:
    """One table out of the APK, as the CSV the game reads."""
    body = blob[SIGNATURE_SIZE:] if blob.startswith(SIGNATURE) else blob
    if body.startswith(ZSTD_MAGIC):
        raise GameDataError(
            "這個版本的表用 zstd 壓縮，要 Python 3.14 的 compression.zstd 才讀得了"
        )
    try:
        return lzma.decompress(
            body[:SHORT_HEADER] + bytes(4) + body[SHORT_HEADER:], format=lzma.FORMAT_ALONE
        )
    except lzma.LZMAError as exc:
        raise GameDataError(f"表解不開：{exc}") from exc


def _rows(text: str) -> tuple[list[str], list[Row]]:
    """A table's header and its rows; the second line names each column's type and is left out."""
    lines = list(csv.reader(io.StringIO(text)))
    header = lines[0]
    return header, [dict(zip(header, line, strict=False)) for line in lines[2:] if line]


def _texts(text: str) -> dict[str, str]:
    """A localization table as TID -> text; its second column is the language."""
    header, rows = _rows(text)
    if header[:1] != ["TID"] or len(header) < 2:
        raise GameDataError(f"語言表的欄位不對：{header[:3]}")
    return {row["TID"]: row[header[1]] for row in rows if row.get(header[1])}


def _number(cell: str) -> int | None:
    cell = cell.strip()
    return int(cell) if cell.lstrip("-").isdigit() else None


def _price(cost: str, resource: str) -> dict[str, int]:
    """A row's price as resource -> amount; equipment writes several, `;`-separated, in both cells."""
    amounts = [part.strip() for part in cost.split(";") if part.strip()]
    if not amounts:
        return {}
    names = [part.strip() for part in resource.split(";") if part.strip()]
    if len(names) != len(amounts):
        raise GameDataError(f"價格 {cost!r} 對不上資源 {resource!r}")
    return {
        RESOURCES.get(name, name): int(amount) for name, amount in zip(names, amounts, strict=True)
    }


def _time_columns(prefix: str, header: list[str]) -> list[tuple[str, int]]:
    """Each time column a table has, with its unit in seconds."""
    return [
        (prefix + name, size)
        for unit, word, size in TIME_UNITS
        for name in (unit, word)
        if prefix + name in header
    ]


def _seconds(row: Row, prefix: str, header: list[str]) -> int | None:
    cells = [(row.get(column, "").strip(), size) for column, size in _time_columns(prefix, header)]
    if not any(cell for cell, _ in cells):
        return None
    return sum(int(cell) * size for cell, size in cells if cell)


def _check_columns(spec: GameTableSpec, header: list[str]) -> None:
    # `upgrade_data` is no entity's: it has neither text nor ids.
    entity = spec is not UPGRADE_DATA
    wanted = ["Name", *spec.needs] + (["TID"] if entity else [])
    wanted += [
        column
        for column in (
            spec.level,
            spec.cost,
            spec.resource,
            spec.boost,
            spec.speeds,
            spec.upgradable,
            spec.upgrades,
        )
        if column
    ]
    if spec.unlock:
        wanted += [TRAINED_IN, spec.unlock, *spec.untrained]
    if entity and spec.prefix is None:
        wanted.append("GlobalID")
    missing = [column for column in wanted if column not in header]
    if spec.time and not _time_columns(spec.time, header):
        missing.append(f"{spec.time}*")
    if missing:
        raise GameDataError(f"{spec.table} 少了欄位 {missing}")


def _levels(
    spec: GameTableSpec, rows: list[Row], header: list[str], night: bool
) -> list[GameLevel]:
    """Every level of one entity, each carrying what buying it takes.

    A blank level cell is the row above's plus one, and a blank resource or
    requirement cell is the row above's, within the entity. Where a row's price
    buys the next level, level L takes the price and time of the row at level
    L-1 and keeps its own requirements. A level written twice keeps its first
    row. In a table with an `unlock` column, the first row's requirement is
    what unlocks it (`_unlock`) in place of its own. A helper's multiplier and
    how many copies may reach a level stay on their own row's level, being no
    price.
    """
    carried: Row = {}
    read: dict[
        int, tuple[dict[Hall, int], dict[str, int], int | None, int | None, int | None]
    ] = {}
    lvl = 0
    for row in rows:
        for column in (spec.resource, *spec.needs):
            if column and row.get(column, "").strip():
                carried[column] = row[column]
        written = _number(row.get(spec.level, "")) if spec.level else None
        lvl = lvl + 1 if written is None else written
        needs: dict[Hall, int] = {}
        for column, hall in spec.needs.items():
            if value := _number(carried.get(column, "")):
                needs[NIGHT_HALLS.get(hall, hall) if night else hall] = value
        if spec.unlock and row is rows[0]:
            needs = _unlock(spec, row)
        price = (
            _price(row.get(spec.cost, ""), carried.get(spec.resource or "", ""))
            if spec.cost
            else {}
        )
        time = _seconds(row, spec.time, header) if spec.time else None
        # A multiplier of 0, the Alchemist's and the Prospector's, speeds nothing.
        multiplier = (_number(row.get(spec.boost, "")) if spec.boost else None) or None
        # Every level but a limited one reads 0 or blank.
        upgradable = (_number(row.get(spec.upgradable, "")) if spec.upgradable else None) or None
        read.setdefault(lvl, (needs, price, time, multiplier, upgradable))
    levels = []
    for lvl, (needs, _, _, multiplier, upgradable) in sorted(read.items()):
        bought = read[lvl] if spec.buys_own_level else read.get(lvl - 1)
        cost, time = (bought[1], bought[2]) if bought else ({}, None)
        levels.append(
            GameLevel(
                lvl=lvl,
                needs=needs,
                cost=cost,
                time=time,
                multiplier=multiplier,
                upgradable=upgradable,
            )
        )
    return levels


def _unlock(spec: GameTableSpec, row: Row) -> dict[Hall, int]:
    """The building that trains a troop or spell, at the level of it its first row says unlocks it.

    Empty for a row that names no building or level, or that a flag marks as
    not unlocked by it.
    """
    building = row.get(TRAINED_IN, "").strip()
    level = _number(row.get(spec.unlock or "", ""))
    if not building or not level or any(row.get(flag) == "TRUE" for flag in spec.untrained):
        return {}
    hall = next((hall for hall, name in HALL_NAMES.items() if name == building), None)
    if hall is None:
        raise GameDataError(f"{spec.table} 的 {row['Name']} 由 {building} 訓練，不認得這棟建築")
    return {hall: level}


def _groups(rows: list[Row]) -> list[list[Row]]:
    """A table's rows by entity: a row with a `Name` starts one."""
    groups: list[list[Row]] = []
    for row in rows:
        if row.get("Name"):
            groups.append([row])
        elif groups:
            groups[-1].append(row)
    return groups


def _priced(text: str) -> dict[str, dict[int, GameLevel]]:
    """`upgrade_data`'s groups by name, each level as its own row writes it."""
    header, rows = _rows(text)
    _check_columns(UPGRADE_DATA, header)
    return {
        group[0]["Name"]: {
            level.lvl: level for level in _levels(UPGRADE_DATA, group, header, night=False)
        }
        for group in _groups(rows)
    }


def _entities(
    spec: GameTableSpec,
    text: str,
    zh: dict[str, str],
    en: dict[str, str],
    priced: dict[str, dict[int, GameLevel]],
) -> Iterator[tuple[str, GameEntity]]:
    """Each entity of one logic table with its internal name.

    Where the table names its prices' group in `upgrade_data` (`priced`), each
    level takes the price, time and requirements of the group's level below it.
    """
    header, rows = _rows(text)
    _check_columns(spec, header)
    for index, group in enumerate(_groups(rows)):
        first = group[0]
        name = first["Name"]
        if spec.prefix is not None:
            data_id = spec.prefix * CLASS_SIZE + index
        elif first["GlobalID"].isdigit():
            data_id = int(first["GlobalID"])
        else:
            raise GameDataError(f"{spec.table} 的 {name} 沒有 GlobalID")
        night = first.get("VillageType") == NIGHT_VILLAGE or name.startswith(NIGHT_PREFIX)
        levels = _levels(spec, group, header, night)
        if spec.upgrades and (upgrades := first.get(spec.upgrades, "").strip()):
            if upgrades not in priced:
                raise GameDataError(
                    f"{spec.table} 的 {name} 的價格在 {upgrades}, upgrade_data 沒有"
                )
            bought = priced[upgrades]
            levels = [
                level.model_copy(
                    update={"needs": paid.needs, "cost": paid.cost, "time": paid.time}
                )
                if (paid := bought.get(level.lvl - 1))
                else level
                for level in levels
            ]
        yield (
            name,
            GameEntity(
                data_id=data_id,
                zh=zh.get(first["TID"]),
                en=en.get(first["TID"]),
                world="night" if night else "day",
                table=spec.table,
                max_lvl=max(level.lvl for level in levels),
                levels=levels,
                speeds=SPEEDS.get(first.get(spec.speeds, "")) if spec.speeds else None,
            ),
        )


def card_icons(zh: str, en: str, tables: dict[GameTable, str]) -> list[CardIcon]:
    """Every battle card the tables name an icon in `ICON_SWF` for, both villages, sorted into `dataset icons`' folders.

    A row the game will not field is left out: disabled, deprecated, a troop's
    secondary unit (a golemite), and a spell whose icon is not a spell's (the
    debris placeholders and pets' rows carry `icon_unit_*`). Rows sharing an
    export within a village (Spell Tower Rage's is Rage's, an event's variant
    of a troop) keep the first.
    """
    names, texts = _texts(zh), _texts(en)
    specs = {spec.table: spec for spec in TABLES}
    icons: list[CardIcon] = []
    seen: set[tuple[World, str]] = set()
    for table in ICON_TABLES:
        spec = specs[table]
        for index, group in enumerate(_groups(_rows(tables[table])[1])):
            row = group[0]
            export = row.get("IconExportName", "").strip()
            if (
                row.get("IconSWF") != ICON_SWF
                or not export
                or any(row.get(flag) == "TRUE" for flag in FIELDED_NOT)
                or (table == "spells" and not export.startswith(SPELL_ICON))
            ):
                continue
            world: World = (
                "night"
                if row.get("VillageType") == NIGHT_VILLAGE or row["Name"].startswith(NIGHT_PREFIX)
                else "day"
            )
            if (world, export) in seen:
                continue
            seen.add((world, export))
            kind: IconKind
            if table == "heroes":
                kind = "heroes"
            elif world == "night" or row.get("ProductionBuilding") == SQUAD_BARRACKS:
                kind = "troops"
            elif row.get("EnabledBySuperLicence") == "TRUE":
                kind = "super_troops"
            elif row.get("EnabledByCalendar") == "TRUE":
                kind = "event"
            elif row.get("ProductionBuilding") == SIEGE_WORKSHOP:
                kind = "siege_machines"
            else:
                kind = "spells" if table == "spells" else "troops"
            icons.append(
                CardIcon(
                    world=world,
                    kind=kind,
                    name=row["Name"],
                    en=texts.get(row["TID"]),
                    zh=names.get(row["TID"]),
                    data_id=spec.prefix * CLASS_SIZE + index
                    if spec.prefix is not None
                    else int(row["GlobalID"]),
                    export=export,
                    ability=row.get("AbilityIcon", "").strip() or None,
                )
            )
    return icons


# What `building_art` leaves out of `buildings.csv`: the rows the game draws
# only in its own single-player levels and tutorial (`BuildingClass` `Npc`,
# `Npc Town Hall`), and the retired rows it keeps under the name `Unused2` to
# `Unused6`, each drawn with another building's art.
NPC_CLASS = "Npc"
UNUSED = "Unused"
WALL_CLASS = "Wall"
# The sceneries `building_art` takes grounds from, by `village_backgrounds.csv`'s
# `HomeType`, and the columns that name a scenery's exports in its `SWF`.
GROUND_HOMES: dict[str, World] = {"HOME": "day", "WAR": "day", "BB": "night"}
GROUND_LAYERS = ("Foreground", "Background", "AdditiveLayer", "TopLayer")
# The columns of a building's level that a blank cell takes from the level
# above, as `SWF` does: a Bomb Tower writes its defender's count and height on
# level 1 only, a Wizard Tower its ground pad.
CARRIED = (
    "SWF",
    "ExportNameBase",
    "DefenderCharacter",
    "DefenderCount",
    "DefenderZ",
    "AltDefenderZ",
)
# Which of a character's drawn directions stands on a tower: an animation with
# directions is exported once per direction, `_1` to `_3` on 19.32.4, and `_1`,
# facing the camera, is the one that matched the archer, wizard and super
# wizard on the exam's real towers (2026-11-30).
FACING = "_1"
# The pose a defender is drawn in, by `animations.csv`'s action name.
IDLE = "idle"


def _world(row: Row) -> World:
    night = row.get("VillageType") == NIGHT_VILLAGE or row["Name"].startswith(NIGHT_PREFIX)
    return "night" if night else "day"


def _footprint(row: Row) -> tuple[int, int] | None:
    width, height = _number(row.get("Width", "")), _number(row.get("Height", ""))
    return (width, height) if width and height else None


def building_art(zh: str, en: str, tables: dict[ArtTable, str]) -> list[ArtItem]:
    """Every building, wall, trap, obstacle and village ground the tables name an export for, each level with the file drawing it.

    A trap marked `Disabled` is left out, and so are the buildings in
    `NPC_CLASS` and `UNUSED`. A ground is each export a scenery's layer columns
    name in its `SWF`, and its `BaseSWF` with no export, whose every export the
    command opens up once it has the file. A level carries its ground pad
    (`ExportNameBase`), the character standing on it (`DefenderCharacter`, drawn
    from `animations.csv`'s idle pose), and its other looks: each weapon mode
    unlocked by its level or one below (`UnlockWeaponMode`, `weapons.csv`), and on
    a Crafting Station (`SeasonalDefense`) every crafted defence's every level.
    """
    names, texts = _texts(zh), _texts(en)
    looks = ArtLooks(
        poses=_idle_poses(tables["animations"]),
        weapons=_weapons(tables["weapons"]),
        crafted=_crafted(tables["seasonal_defense_archetypes"], tables["special_abilities"]),
    )
    return [
        *_leveled_art(tables["buildings"], "BuildingLevel", names, texts, looks),
        *_leveled_art(tables["traps"], "Level", names, texts, looks),
        *(
            _art_item(
                row, "obstacle", [ArtLevel(lvl=1, swf=row["SWF"], export=export)], names, texts
            )
            for row in _rows(tables["obstacles"])[1]
            if row.get("Name") and row.get("SWF") and (export := row.get("ExportName", "").strip())
        ),
        *_ground_art(tables["village_backgrounds"], names, texts),
    ]


def _art_item(
    row: Row, kind: ArtKind, levels: list[ArtLevel], names: dict[str, str], texts: dict[str, str]
) -> ArtItem:
    """An `ArtItem` named and numbered from the first row of its entity."""
    return ArtItem(
        world=_world(row),
        kind=kind,
        name=row["Name"],
        en=texts.get(row.get("TID", "")),
        zh=names.get(row.get("TID", "")),
        data_id=_number(row.get("GlobalID", "")),
        footprint=_footprint(row),
        levels=levels,
    )


def _idle_poses(text: str) -> dict[str, ArtDefender]:
    """Each character of `animations.csv` standing idle: the file and export of the pose facing the camera, and its scale.

    The table is a block per character, a line with its name, then its own
    header and types, then one row per action, so its columns differ from
    block to block. A pose with directions is exported once per direction.
    """
    poses: dict[str, ArtDefender] = {}
    lines = list(csv.reader(io.StringIO(text)))
    for at, line in enumerate(lines):
        if not line or not line[0]:
            continue
        header = lines[at + 1] if at + 1 < len(lines) else []
        for row in lines[at + 3 :]:
            if not row or row[0]:
                break
            action = dict(zip(header, row, strict=False))
            if action.get("Name") == IDLE and action.get("SWF") and action.get("ExportName"):
                directed = action.get("HasDirections") == "TRUE"
                poses[line[0]] = ArtDefender(
                    swf=action["SWF"],
                    export=action["ExportName"] + (FACING if directed else ""),
                    scale=(_number(action.get("Scale", "")) or 100) / 100,
                    z=0,
                )
                break
    return poses


def _weapons(text: str) -> dict[str, dict[int, tuple[str, str]]]:
    """Each weapon of `weapons.csv` by name: its file and export at each level, the file carrying down."""
    weapons: dict[str, dict[int, tuple[str, str]]] = {}
    for group in _groups(_rows(text)[1]):
        swf, levels = "", {}
        for index, row in enumerate(group, start=1):
            swf = row.get("SWF") or swf
            if swf and (export := row.get("ExportName", "").strip()):
                levels[_number(row.get("Level", "")) or index] = (swf, export)
        weapons[group[0]["Name"]] = levels
    return weapons


def _crafted(archetypes: str, abilities: str) -> list[ArtMode]:
    """Every crafted defence a Crafting Station can carry, each level a look named for its defence and level: the export its special ability draws instead of the station's, the file where it names one, and its ground pad.

    Two defences drawn from the same export (the Slowdown Tower is drawn as the
    Hook Tower) keep the first.
    """
    by_name = {group[0]["Name"]: group for group in _groups(_rows(abilities)[1])}
    modes: list[ArtMode] = []
    taken: set[str] = set()
    for archetype in _rows(archetypes)[1]:
        swf, base = "", None
        for index, row in enumerate(by_name.get(archetype.get("SpecialAbility", ""), []), start=1):
            swf = row.get("OverrideSWF") or swf
            base = row.get("OverrideExportNameBase") or base
            export = row.get("OverrideExportName", "").strip()
            if export and export not in taken:
                taken.add(export)
                modes.append(
                    ArtMode(
                        name=f"{_mode_name(archetype['Name'])}_{index}",
                        swf=swf,
                        export=export,
                        base=base,
                    )
                )
    return modes


def _mode_name(text: str) -> str:
    """A table's name for a mode or a defence as a variant spells it: `HookTower` and `Hook Tower` both `hook_tower`."""
    split = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    return re.sub(r"[^0-9a-z]+", "_", split.lower()).strip("_")


def _level_looks(
    row: Row, level: int, carried: Row, unlocked: list[str], looks: ArtLooks
) -> tuple[str | None, ArtDefender | None, list[ArtMode]]:
    """A level's ground pad, defender and other looks, out of its row (its entity's name on it), its level and the cells carried down to it."""
    defender = None
    if (pose := looks.poses.get(carried.get("DefenderCharacter", ""))) is not None:
        defender = pose.model_copy(
            update={
                "count": _number(carried.get("DefenderCount", "")) or 1,
                "z": _number(carried.get("DefenderZ", "")) or 0,
                "alt_z": _number(carried.get("AltDefenderZ", "")),
            }
        )
    modes = []
    for weapon in unlocked:
        levels = looks.weapons.get(weapon, {})
        if (found := levels.get(level)) is not None:
            name = _mode_name(weapon.removeprefix(row.get("Name", "").replace(" ", "")))
            modes.append(ArtMode(name=name, swf=found[0], export=found[1]))
    if row.get("SeasonalDefense") == "TRUE":
        modes.extend(
            mode.model_copy(update={"swf": mode.swf or carried["SWF"]}) for mode in looks.crafted
        )
    return carried.get("ExportNameBase") or None, defender, modes


def _leveled_art(
    text: str, level_column: str, names: dict[str, str], texts: dict[str, str], looks: ArtLooks
) -> Iterator[ArtItem]:
    """The buildings, walls or traps of one table, each level's export and the file drawing it, with the cells `CARRIED` down from the levels above."""
    for group in _groups(_rows(text)[1]):
        first = group[0]
        building_class = first.get("BuildingClass", "")
        if (
            first.get("Disabled") == "TRUE"
            or building_class.startswith(NPC_CLASS)
            or first["Name"].startswith(UNUSED)
        ):
            continue
        carried: Row = {}
        unlocked: list[str] = []
        levels = []
        for index, row in enumerate(group, start=1):
            carried |= {column: row[column] for column in CARRIED if row.get(column)}
            if mode := row.get("UnlockWeaponMode"):
                unlocked.append(mode)
            swf = carried.get("SWF", "")
            if swf and (export := row.get("ExportName", "").strip()):
                lvl = _number(row.get(level_column, "")) or index
                base, defender, modes = _level_looks(
                    row | {"Name": first["Name"]}, lvl, carried, unlocked, looks
                )
                levels.append(
                    ArtLevel(
                        lvl=lvl,
                        swf=swf,
                        export=export,
                        alt=row.get("AlternateExportName", "").strip() or None,
                        base=base,
                        defender=defender,
                        modes=modes,
                    )
                )
        kind: ArtKind = (
            "trap"
            if level_column == "Level"
            else "wall"
            if building_class == WALL_CLASS
            else "building"
        )
        if levels:
            yield _art_item(first, kind, levels, names, texts)


def _ground_art(text: str, names: dict[str, str], texts: dict[str, str]) -> Iterator[ArtItem]:
    """Each scenery's grounds: an item per export its layer columns name, and one for its base file with no export."""
    for row in _rows(text)[1]:
        world = GROUND_HOMES.get(row.get("HomeType", ""))
        if not row.get("Name") or world is None:
            continue
        layers = [
            ArtLevel(lvl=1, swf=row["SWF"], export=row[column].strip())
            for column in GROUND_LAYERS
            if row.get("SWF") and row.get(column, "").strip()
        ]
        if row.get("BaseSWF"):
            layers.append(ArtLevel(lvl=1, swf=row["BaseSWF"], export=""))
        for layer in layers:
            yield ArtItem(
                world=world,
                kind="ground",
                name=row["Name"],
                en=texts.get(row.get("TID", "")),
                zh=names.get(row.get("TID", "")),
                levels=[layer],
            )


# The second UI sprite file holding Builder Base 2.0's `currently_attacked` marker,
# and the medal event sprite file holding event-currency collector bubbles.
UI_BB2_SWF = "sc/ui_bb2.sc"
MEDAL_EVENT_SWF = "sc/medal_event_supertroop.sc"
# The resource rows of `resources.csv` whose overhead bubbles `dataset bubbles`
# draws, each as (Name, world, kind, stem): `ResourceIconExportName` draws the
# normal bubble and `<export>_full` the full one, both from `ICON_SWF`.
RESOURCE_BUBBLES: tuple[tuple[str, BubbleWorld, BubbleKind, str], ...] = (
    ("Gold", "day", "collector", "gold"),
    ("Elixir", "day", "collector", "elixir"),
    ("DarkElixir", "day", "collector", "dark_elixir"),
    ("Gold2", "night", "collector", "gold"),
    ("Elixir2", "night", "collector", "elixir"),
    ("Diamonds", "night", "collector", "gem"),
    ("CapitalResource", "day", "marker", "capital_resource"),
    ("SourElixir", "day", "event", "sour_elixir"),
)
# Fixed overhead UI bubbles that no CSV column names, each with its optional
# localization TID for `en` and `zh`.
UI_BUBBLES: tuple[tuple[BubbleSpec, str | None], ...] = (
    (
        BubbleSpec(
            world="day",
            kind="marker",
            stem="treasury_full",
            class_id="day_treasury_full",
            name="TreasuryFull",
            full=True,
            swf=ICON_SWF,
            export="building_resources_treasury_full",
        ),
        "TID_TREASURY_WINDOW_TITLE",
    ),
    (
        BubbleSpec(
            world="day",
            kind="marker",
            stem="villager_ready",
            class_id="day_villager_ready",
            name="VillagerReady",
            swf=ICON_SWF,
            export="building_resources_villager_ready",
        ),
        "TID_BUILDING_VILLAGER_APPRENTICE",
    ),
    (
        BubbleSpec(
            world="day",
            kind="marker",
            stem="boat_notice",
            class_id="day_boat_notice",
            name="BoatNotice",
            swf=ICON_SWF,
            export="change_village",
            hidden=("v1_army_notice",),
        ),
        "TID_VILLAGE_OBJECT_SHIP",
    ),
    (
        BubbleSpec(
            world="night",
            kind="marker",
            stem="clock_tower_boost",
            class_id="night_clock_tower_boost",
            name="ClockTowerBoost",
            swf=ICON_SWF,
            export="building_clock_tower_boost_now",
        ),
        "TID_BUILDING_CLOCK_TOWER",
    ),
    (
        BubbleSpec(
            world="night",
            kind="marker",
            stem="cart_attacked",
            class_id="night_cart_attacked",
            name="CartAttacked",
            swf=UI_BB2_SWF,
            export="currently_attacked",
        ),
        "TID_BB_LOOT_CART_POPUP_TITLE",
    ),
    (
        BubbleSpec(
            world="night",
            kind="marker",
            stem="boat_notice",
            class_id="night_boat_notice",
            name="BoatNotice",
            swf=ICON_SWF,
            export="change_village",
            hidden=("v2_army_notice",),
        ),
        "TID_VILLAGE_OBJECT_SHIP",
    ),
    (
        BubbleSpec(
            world="shared",
            kind="marker",
            stem="boat",
            class_id="boat",
            name="Boat",
            swf=ICON_SWF,
            export="change_village",
            hidden=("v1_army_notice", "v2_army_notice"),
        ),
        "TID_VILLAGE_OBJECT_SHIP",
    ),
    (
        BubbleSpec(
            world="shared",
            kind="notice",
            stem="upgrade_available",
            class_id="upgrade_available",
            name="UpgradeAvailable",
            swf=ICON_SWF,
            export="building_upgrade_available",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="shared",
            kind="notice",
            stem="generic_claim",
            class_id="generic_claim",
            name="GenericClaim",
            swf=ICON_SWF,
            export="building_generic_claim",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="shared",
            kind="notice",
            stem="generic_notification",
            class_id="generic_notification",
            name="GenericNotification",
            swf=ICON_SWF,
            export="building_generic_notification",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="day",
            kind="event",
            stem="medal_elixir",
            class_id="day_medal_elixir",
            name="MedalElixir",
            swf=MEDAL_EVENT_SWF,
            export="me_building_resources_elixir",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="day",
            kind="event",
            stem="medal_elixir_full",
            class_id="day_medal_elixir_full",
            name="MedalElixir",
            full=True,
            swf=MEDAL_EVENT_SWF,
            export="me_building_resources_elixir_full",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="shared",
            kind="event",
            stem="calendar",
            class_id="event_calendar",
            name="EventCalendar",
            swf=ICON_SWF,
            export="building_resources_event",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="shared",
            kind="event",
            stem="claim_item",
            class_id="event_claim_item",
            name="EventClaimItem",
            swf=ICON_SWF,
            export="building_resources_claim_item",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="day",
            kind="event",
            stem="clan_games_task",
            class_id="day_clan_games_task",
            name="ClanGamesTask",
            swf=ICON_SWF,
            export="building_clan_games_task",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="day",
            kind="event",
            stem="hero_journey_task",
            class_id="day_hero_journey_task",
            name="HeroJourneyTask",
            swf=ICON_SWF,
            export="building_hero_journey_task",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="shared",
            kind="bar",
            stem="building_progress",
            class_id="building_progress_bar",
            name="BuildingProgressBar",
            swf=ICON_SWF,
            export="building_progress_bar",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="night",
            kind="bar",
            stem="clock_tower_progress",
            class_id="night_clock_tower_progress_bar",
            name="ClockTowerProgressBar",
            swf=ICON_SWF,
            export="clocktower_progress_bar",
        ),
        "TID_BUILDING_CLOCK_TOWER",
    ),
    (
        BubbleSpec(
            world="shared",
            kind="bar",
            stem="training_progress",
            class_id="training_progress_bar",
            name="TrainingProgressBar",
            swf=ICON_SWF,
            export="training_progress_bar",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="day",
            kind="bar",
            stem="request_cooldown",
            class_id="day_request_cooldown_bar",
            name="RequestCooldownBar",
            swf=ICON_SWF,
            export="request_cool_down_bar",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="shared",
            kind="text_bubble",
            stem="small",
            class_id="small_bubble",
            name="SmallBubble",
            swf=ICON_SWF,
            export="small_bubble",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="shared",
            kind="text_bubble",
            stem="big",
            class_id="big_bubble",
            name="BigBubble",
            swf=ICON_SWF,
            export="big_bubble",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="shared",
            kind="text_bubble",
            stem="big2",
            class_id="big_bubble2",
            name="BigBubble2",
            swf=ICON_SWF,
            export="big_bubble2",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="shared",
            kind="text_bubble",
            stem="big3",
            class_id="big_bubble3",
            name="BigBubble3",
            swf=ICON_SWF,
            export="big_bubble3",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="shared",
            kind="text_bubble",
            stem="resource_full",
            class_id="resource_full_bubble",
            name="ResourceFullBubble",
            full=True,
            swf=ICON_SWF,
            export="big_bubble_resource_full",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="day",
            kind="text_bubble",
            stem="loot_2_res",
            class_id="day_loot_2_res",
            name="Loot2Res",
            swf=ICON_SWF,
            export="loot_bubble_2_res",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="day",
            kind="text_bubble",
            stem="loot_3_res",
            class_id="day_loot_3_res",
            name="Loot3Res",
            swf=ICON_SWF,
            export="loot_bubble_3_res",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="day",
            kind="text_bubble",
            stem="loot_multiply",
            class_id="day_loot_multiply",
            name="LootMultiply",
            swf=ICON_SWF,
            export="loot_bubble_collect_multiply",
        ),
        None,
    ),
    (
        BubbleSpec(
            world="shared",
            kind="text_bubble",
            stem="villager",
            class_id="villager_bubble",
            name="VillagerBubble",
            swf=ICON_SWF,
            export="villager_bubble",
        ),
        None,
    ),
)


def overhead_bubbles(zh: str, en: str, resources: str) -> list[BubbleSpec]:
    """Every overhead bubble `dataset bubbles` draws: the 16 resource bubbles named by `resources.csv` and the 29 fixed UI bubbles."""
    names, texts = _texts(zh), _texts(en)
    by_name = {row["Name"]: row for row in _rows(resources)[1] if row.get("Name")}
    specs: list[BubbleSpec] = []
    for resource_name, world, kind, stem in RESOURCE_BUBBLES:
        row = by_name.get(resource_name)
        if row is None or not (export := row.get("ResourceIconExportName", "").strip()):
            continue
        tid = row.get("TID", "")
        localized_en, localized_zh = texts.get(tid), names.get(tid)
        for full, suffix in ((False, ""), (True, "_full")):
            specs.append(
                BubbleSpec(
                    world=world,
                    kind=kind,
                    stem=f"{stem}{suffix}",
                    class_id=f"{world}_{stem}{suffix}",
                    name=resource_name,
                    en=localized_en,
                    zh=localized_zh,
                    full=full,
                    swf=ICON_SWF,
                    export=f"{export}{suffix}",
                )
            )
    for spec, tid in UI_BUBBLES:
        specs.append(
            spec.model_copy(
                update={
                    "en": texts.get(tid) if tid else None,
                    "zh": names.get(tid) if tid else None,
                }
            )
        )
    return specs


def build(version: str, zh: str, en: str, tables: dict[GameTable, str]) -> GameEntities:
    """Every entity of one game version, out of its two localization tables and its logic tables.

    Raises `GameDataError` where the tables have moved away from what is read
    here — a column renamed, a hall a requirement names that the buildings no
    longer hold — rather than writing a file that is quietly short.
    """
    names, texts = _texts(zh), _texts(en)
    priced = _priced(tables[UPGRADE_DATA.table])
    entities: list[GameEntity] = []
    buildings: dict[str, int] = {}
    for spec in TABLES:
        for name, entity in _entities(spec, tables[spec.table], names, texts, priced):
            entities.append(entity)
            if spec.table == "buildings":
                buildings.setdefault(name, entity.data_id)
    halls = {hall: buildings[name] for hall, name in HALL_NAMES.items() if name in buildings}
    named = {hall for entity in entities for level in entity.levels for hall in level.needs}
    if missing := named - halls.keys():
        raise GameDataError(f"建築表裡找不到 {sorted(missing)}")
    return GameEntities(
        game_version=version,
        reading=READING,
        halls=halls,
        entities=sorted(entities, key=lambda entity: entity.data_id),
    )
