from pathlib import Path

APP_NAME = "AI CoC"
# The company name in the executable's Windows file properties, which is the
# whole of what it is for now that no setting lives in the registry.
ORGANISATION = "Mai0313"

COC_PACKAGE = "com.supercell.clashofclans"
DEFAULT_GEMINI_MODEL = "gemini-4-argon"
# The only model the Decisions API has, which `ai_coc decision` asks by default.
DECISION_MODEL = "gemini-decision-1"
DEFAULT_ADB_HOST = "127.0.0.1"
# The plan files a village plays unless the settings file's `plans` names another.
DEFAULT_DAY_PLAN = "dragon_balloon_top_right.json"
DEFAULT_NIGHT_PLAN = "night_flat.json"
# What a `plans` value or `attack --plan` says to ask Gemini each battle.
AI_PLAN = "ai"


def data_root() -> Path:
    root = Path.home() / ".ai_coc"
    root.mkdir(parents=True, exist_ok=True)
    return root


def input_root() -> Path:
    """Where the app reads its inputs from: the settings file, the game's tables and the models.

    That is the main checkout's git-ignored `data/`, the same folder from every
    worktree of it, so a loop in the main checkout and a live test in a
    worktree read the same files. A package that runs from no checkout, an
    installed wheel or the PyInstaller build, keeps them in `data_root()`.
    """
    root = Path(__file__).resolve().parents[2]
    git = root / ".git"
    if git.is_file():
        # A linked worktree: `.git` names its own git dir, whose `commondir`
        # leads to the main checkout's.
        gitdir = root / git.read_text(encoding="utf-8").removeprefix("gitdir:").strip()
        common = gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()
        root = common.resolve().parent
    elif not git.is_dir():
        return data_root()
    folder = root / "data"
    folder.mkdir(exist_ok=True)
    return folder


ACCOUNT_JSON_DIR = data_root() / "account_json"
ACCOUNT_JSON_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR = data_root() / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

# How long a run's recorded frames are kept. **The log beside them is never
# culled**, and the size split is what makes that easy to draw: measured across
# 438 runs on this machine, 11 456 PNGs came to 27.2 GB while everything else
# in those directories came to 4.6 MB. The directory names
# are the history and `grep -r` over the logs is how a pattern is found across
# runs, so those cost nothing worth reclaiming; a week-old frame nobody has
# opened is the whole of it.
FRAME_RETENTION_DAYS = 7

# Which command is driving the emulator, and whether it has been asked to stand
# down. Stopping a headless run has to be a file rather than a signal: whatever
# put it in the background cannot send it a Ctrl-C — and a killed process
# never reaches the `KeyboardInterrupt` handler, which leaves the army on the
# field and the game on a screen the next run cannot get home from.
#
# **One file answering both questions, because they are one question asked at
# two moments.** It replaced a `stop` flag that existed only while somebody was
# asking, so nothing on this machine recorded that a run was under way: a second
# session had no way to tell a farming run from an idle emulator and was told in
# the chat instead, which is a step the person driving has to remember on every
# session and which nothing catches when they forget.
#
# **Never deleted, so `idle` is a record rather than an absence.** A file that
# existed only while a run did could not separate "nothing has run" from "a run
# just finished", and the second is what a session wanting the screen actually
# asks. Deleting it by hand still stands the loop down, which is the one move
# left to somebody whose agent has died mid-run and who would otherwise be in
# the task manager looking for a pid.
STATE_PATH = data_root() / "state.json"

# Every run's milestones, one JSON line each: its start and end, the emulator
# changing hands, each round of an attack series, and every warning. Kept
# outside `logs/`, which the user has wiped by hand, so the history and the way
# into each run's directory survive it; the directory stays the full record.
JOURNAL_PATH = data_root() / "runs.jsonl"

# The game's own tables, one folder per game version (`ai_coc gamedata`):
# the decoded CSVs as the game ships them, and the `entities.json` built from
# them. Created on the first extraction, not here.
GAME_DATA_DIR = input_root() / "game_data"

# The models `ai_coc detect` runs, each the two files coc-vision's export
# writes, copied here by hand for now. Created by whoever puts them here.
MODELS_DIR = input_root() / "models"
