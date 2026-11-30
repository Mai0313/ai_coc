"""The game's own tables, read off the emulator once per game version and kept under `data/game_data/` in the main checkout.

A version's folder holds the decoded CSVs as the game ships them (`cnt.csv`,
`texts.csv`, `logic/<table>.csv`) and `entities.json` (`GameEntities`) built
from them. Only files are read, over ADB, and nothing touches the screen.
"""

from __future__ import annotations

import re
import struct
from typing import TYPE_CHECKING
import logging

from ai_coc.models import GameEntities, GameDataReport
from ai_coc.constants import COC_PACKAGE, GAME_DATA_DIR
from ai_coc.parsers.gamedata import TABLES, READING, UPGRADE_DATA, GameDataError, build, decode

if TYPE_CHECKING:
    from pathlib import Path
    from collections.abc import Callable, Iterable

    from ai_coc.models import ArtTable
    from ai_coc.adapters.adb import AdbController

logger = logging.getLogger(__name__)

# The split APK the game installs its assets in; on 18.647.5 none of the tables
# is anywhere else. The shell user can read it, and the device's `unzip -p`
# streams one member out of its 651 MB without copying anything, all eleven in
# 0.56 s. A member it does not find comes back empty with exit 0, which is
# how a missing one is told.
ASSET_PACK = "split_install_time_asset_pack.apk"
LOCALIZATION = {"cnt": "assets/localization/cnt.csv", "texts": "assets/localization/texts.csv"}
ENTITIES = "entities.json"
MEMBER_WAIT = 30
# The tables the pack keeps under `assets/csv/` with the client's own data
# rather than under `assets/logic/`: the characters' animations.
CLIENT_TABLES = ("animations",)
# Where the pack keeps its sprite files, what each one's own path starts with,
# and how much of each `attachments` peeks at: a header with any path the
# game uses fits. A texture is 16 MB, which ADB moves in about a second.
ATTACHMENTS = "assets/base-attachments/"
SOURCE_ASSETS = "source_assets:/"
HEADER_PEEK = 96
ATTACHMENT_SCAN_WAIT = 120
ATTACHMENT_WAIT = 60


def installed_version(adb: AdbController) -> str:
    """The game version the emulator has installed, as `dumpsys package` names it."""
    found = re.search(r"versionName=(\S+)", adb.shell(["dumpsys", "package", COC_PACKAGE]))
    # Held to what a version looks like, since it becomes a folder name.
    if found is None or not re.fullmatch(r"\d[\w.-]*", found.group(1)):
        raise GameDataError(f"讀不到 {COC_PACKAGE} 的版本")
    return found.group(1)


def _asset_pack(adb: AdbController) -> str:
    for line in adb.shell(["pm", "path", COC_PACKAGE]).splitlines():
        path = line.strip().removeprefix("package:")
        if path.endswith(f"/{ASSET_PACK}"):
            return path
    raise GameDataError(f"{COC_PACKAGE} 沒有 {ASSET_PACK}")


def _member(adb: AdbController, apk: str, member: str) -> bytes:
    blob = adb.shell_bytes(["unzip", "-p", apk, member], timeout=MEMBER_WAIT)
    if not blob:
        raise GameDataError(f"{ASSET_PACK} 裡沒有 {member}")
    return decode(blob)


def pack_tables(adb: AdbController, tables: Iterable[ArtTable]) -> dict[ArtTable, str]:
    """Tables `game_data` does not keep, read off the asset pack as text, by table name: a logic table, or one of `CLIENT_TABLES`."""
    apk = _asset_pack(adb)
    return {
        table: _member(
            adb, apk, f"assets/{'csv' if table in CLIENT_TABLES else 'logic'}/{table}.csv"
        ).decode("utf-8")
        for table in tables
    }


def attachments(adb: AdbController, wanted: Callable[[str], bool]) -> dict[str, bytes]:
    """The asset pack's sprite files whose source path `wanted` takes, by that path (`sc/ui.sc`), each without its header.

    The pack keeps them under hash names that nothing on 19.32.4 maps to a path
    (not `assets.scdb`, not `fingerprint.json`); each attachment names its own
    in a header of u32 1, the header's size, the path's length and the path.
    One shell call prints every attachment's first bytes, about 19 s for
    2,803 of them, and each one wanted is read whole after that. The members
    are stored, not deflated, so reading one does not cost the rest.
    """
    apk = _asset_pack(adb)
    listing = adb.shell(
        f"for m in $(unzip -l '{apk}' '{ATTACHMENTS}*' | grep -o '{ATTACHMENTS}[0-9a-f]*\\.scattachment');"
        f" do echo \"$m $(unzip -p '{apk}' $m | head -c {HEADER_PEEK} | od -An -tx1 | tr -d ' \\n')\"; done",
        timeout=ATTACHMENT_SCAN_WAIT,
    )
    found = {}
    for line in listing.splitlines():
        # Anything else on the line (an error unzip wrote) is no header.
        if not (parts := re.fullmatch(r"(\S+) ((?:[0-9a-f]{2}){12,})", line.strip())):
            continue
        member, peek = parts[1], bytes.fromhex(parts[2])
        _, _, size = struct.unpack_from("<III", peek)
        path = peek[12 : 12 + size].decode("utf-8", "replace").removeprefix(SOURCE_ASSETS)
        if wanted(path):
            found[path] = member
    out = {}
    for path, member in found.items():
        blob = adb.shell_bytes(["unzip", "-p", apk, member], timeout=ATTACHMENT_WAIT)
        out[path] = blob[struct.unpack_from("<I", blob, 4)[0] :]
    logger.info("Read %s out of %s", sorted(out), ASSET_PACK)
    return out


def _extract(adb: AdbController, version: str) -> GameEntities:
    """Read one version's tables off the emulator and write its folder.

    Everything is decoded and read before the first file is written, so a
    table this code cannot read leaves the folder as it was. `entities.json`
    goes last: one cut short does not parse, and the next run extracts again.
    """
    apk = _asset_pack(adb)
    texts = {name: _member(adb, apk, member) for name, member in LOCALIZATION.items()}
    tables = {
        spec.table: _member(adb, apk, f"assets/logic/{spec.table}.csv")
        for spec in (*TABLES, UPGRADE_DATA)
    }
    entities = build(
        version,
        texts["cnt"].decode("utf-8"),
        texts["texts"].decode("utf-8"),
        {table: blob.decode("utf-8") for table, blob in tables.items()},
    )
    folder = GAME_DATA_DIR / version
    (folder / "logic").mkdir(parents=True, exist_ok=True)
    for name, blob in texts.items():
        (folder / f"{name}.csv").write_bytes(blob)
    for table, blob in tables.items():
        (folder / "logic" / f"{table}.csv").write_bytes(blob)
    (folder / ENTITIES).write_text(entities.model_dump_json(indent=1), encoding="utf-8")
    return entities


def _kept(folder: Path) -> GameEntities | None:
    """A version folder's `entities.json`, or None when it has none this code can read."""
    path = folder / ENTITIES
    if not path.exists():
        return None
    try:
        return GameEntities.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("%s does not read as this code's tables", path, exc_info=True)
        return None


def _version_key(folder: Path) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", folder.name))


def newest_kept() -> tuple[Path, GameEntities] | None:
    """The newest version folder whose tables this code can read, without asking the emulator."""
    for folder in sorted(GAME_DATA_DIR.glob("*/"), key=_version_key, reverse=True):
        if (kept := _kept(folder)) is not None:
            return folder, kept
    return None


def game_data(connect: Callable[[], AdbController], refresh: bool = False) -> GameDataReport:
    """The installed version's tables: kept ones when the version was read before, else read now.

    `refresh` reads them again whatever is kept. `connect` is called inside, so
    an emulator that is down falls back like any other failure: to the newest
    version kept on disk, with a warning. With nothing kept the failure is
    raised.
    """
    installed = None
    try:
        adb = connect()
        installed = installed_version(adb)
        folder = GAME_DATA_DIR / installed
        kept = None if refresh else _kept(folder)
        if kept is not None and kept.reading != READING:
            logger.info(
                "The tables kept for %s were read by older code; reading them again", installed
            )
        elif kept is not None:
            logger.info("Using the tables kept for %s in %s", installed, folder)
            return GameDataReport(
                outcome="cached", installed=installed, directory=folder, tables=kept
            )
        tables = _extract(adb, installed)
        logger.info(
            "Read %d entities of %s off the emulator into %s",
            len(tables.entities),
            installed,
            folder,
        )
        return GameDataReport(
            outcome="extracted", installed=installed, directory=folder, tables=tables
        )
    # RuntimeError covers ADB failing and the emulator being down; ValueError
    # covers tables this code cannot read, and a file that does not decode.
    except (RuntimeError, OSError, ValueError):
        if (newest := newest_kept()) is None:
            raise
        folder, kept = newest
        logger.warning(
            "Could not read the game's tables off the emulator; using %s's",
            folder.name,
            exc_info=True,
        )
        return GameDataReport(
            outcome="fallback", installed=installed, directory=folder, tables=kept
        )
