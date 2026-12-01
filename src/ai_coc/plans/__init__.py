"""Written-out attack plans, so a tactic can be read, edited and replayed as a file.

Which plan a village plays is the settings file's `plans` section: a plan file
here by name, a path, or `ai` to ask Gemini each battle. The files named in
`constants.DEFAULT_DAY_PLAN` and `DEFAULT_NIGHT_PLAN` are what a village plays
with no setting, and what it falls back to when Gemini cannot answer. Every plan
here is the user's own, so a change to one is asked for first.
"""

from __future__ import annotations

from typing import Annotated
from pathlib import Path

from pydantic import Tag, TypeAdapter, Discriminator

from ai_coc.models import World, NightPlan, AttackPlan
from ai_coc.constants import AI_PLAN, DEFAULT_DAY_PLAN, DEFAULT_NIGHT_PLAN

# Beside this module for the same reason as the prompts: PyInstaller lays the
# bundle out as a directory tree, so a path relative to the module finds these
# frozen or not, given the matching `--add-data`.
PLAN_DIR = Path(__file__).parent
# The plans here, which `--plan` and the settings file take by name, with or
# without `.json`. A day plan and a night plan alike; the file says which.
NAMES = tuple(sorted(path.stem for path in PLAN_DIR.glob("*.json")))


def is_ai(value: str) -> bool:
    """Whether a `plans` value or `--plan` asks Gemini instead of naming a plan."""
    return value.strip().lower() == AI_PLAN


def _kind(data: object) -> str:
    """Which village a plan document is for: only a home village plan has `steps`."""
    return "day" if isinstance(data, dict) and "steps" in data else "night"


# Either village's plan, decided before validating so a hand-edited file that
# is slightly wrong reports its own type's errors rather than both types'.
_EITHER: TypeAdapter[AttackPlan | NightPlan] = TypeAdapter(
    Annotated[
        Annotated[AttackPlan, Tag("day")] | Annotated[NightPlan, Tag("night")],
        Discriminator(_kind),
    ]
)


def load(path: Path) -> AttackPlan:
    return AttackPlan.model_validate_json(path.read_text(encoding="utf-8"))


def load_any(path: Path) -> AttackPlan | NightPlan:
    """A written plan for whichever village it was written for."""
    return _EITHER.validate_json(path.read_text(encoding="utf-8"))


def resolve(value: str) -> AttackPlan | NightPlan:
    """The plan a `plans` value or `--plan` names: a file shipped here, else a path.

    A shipped file wins over a path of the same name, so `night_flat` is the
    one beside this module wherever the command runs.
    """
    stem = value.removesuffix(".json")
    if stem and Path(stem).name == stem and (shipped := PLAN_DIR / f"{stem}.json").is_file():
        return load_any(shipped)
    if Path(value).is_file():
        return load_any(Path(value))
    raise FileNotFoundError(f"no plan {value!r}: not one of {', '.join(NAMES)}, and no such file")


def default_day() -> AttackPlan:
    """The home village's plan where nothing is configured, and where Gemini cannot answer: the generic plan in screen points."""
    return load(PLAN_DIR / DEFAULT_DAY_PLAN)


def default_night() -> NightPlan:
    """The builder base's plan where nothing is configured, and where Gemini cannot answer.

    Its whole tactic is the drop line, because that mode has nothing else to
    decide: no spells to place and no ability moment to pick, since the machine
    recharges instead of firing once. So this is a shorter document than
    the home village's rather than a poorer one.
    """
    return load_night(PLAN_DIR / DEFAULT_NIGHT_PLAN)


def default(world: World) -> AttackPlan | NightPlan:
    """The shipped default of one village."""
    return default_day() if world == "day" else default_night()


def no_lattice() -> AttackPlan:
    """What a battle plays when a plan names tiles and its lattice will not fit: written in screen points."""
    return load(PLAN_DIR / "day_flat.json")


def load_night(path: Path) -> NightPlan:
    """One builder base plan off disk; a handed-in one goes through `load_any`."""
    return NightPlan.model_validate_json(path.read_text(encoding="utf-8"))
