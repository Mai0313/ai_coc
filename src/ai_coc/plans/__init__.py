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

from ai_coc.models import World, NightPlan, TilePoint, AttackPlan, ScreenPoint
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


# The tile lattice of the median battle opening, before the attack loop drags
# the camera, so tiles turn into screen points the loop carries by its drag like
# any other: the median of 18 home openings of 2026-11-30 and 12-01, each with
# the drag its run logged taken off (`opening.png` is kept after the drag).
# Single battles stood up to 1.7 tiles off it (period 19.02 to 20.82, u0 281 to
# 360, v0 455 to 574), which the red-line fit absorbs for the troops and the
# spells take as it comes; Wei chose that over fitting each battle's lattice,
# which failed on 4 of 33 battles (2026-12-01).
REFERENCE_PERIOD = 20.15
REFERENCE_U0 = 336.42
REFERENCE_V0 = 529.54
# A troop line named on the map's edge goes one line in, outside the red line
# that sits on line 48 (or 2) on most villages; the loop's red-line fit then
# moves it onto the village's own.
TROOP_INSET = 1.0


def _screen(point: TilePoint) -> ScreenPoint:
    u = REFERENCE_U0 - point.i * REFERENCE_PERIOD
    v = REFERENCE_V0 + point.j * REFERENCE_PERIOD
    return ScreenPoint(x_pct=round((v - u) / 1.5 / 16, 2), y_pct=round((u + v) / 2 / 9, 2))


def _inward(point: TilePoint) -> TilePoint:
    i, j = point.i, point.j
    for side in point.sides():
        i, j = {
            "A": (i, j + TROOP_INSET),
            "B": (i - TROOP_INSET, j),
            "C": (i + TROOP_INSET, j),
            "D": (i, j - TROOP_INSET),
        }[side]
    return TilePoint(i=i, j=j)


def on_screen(plan: AttackPlan) -> AttackPlan:
    """A plan written in tiles as the screen points every battle plays; a screen-point plan as it is."""
    if not plan.tiled:
        return plan
    steps = [
        step.model_copy(
            update={
                "at": [
                    _screen(_inward(p) if step.act == "troops" else p)
                    if isinstance(p, TilePoint)
                    else p
                    for p in step.at
                ]
            }
        )
        for step in plan.steps
    ]
    return plan.model_copy(update={"steps": steps})


def load(path: Path) -> AttackPlan:
    return on_screen(AttackPlan.model_validate_json(path.read_text(encoding="utf-8")))


def load_any(path: Path) -> AttackPlan | NightPlan:
    """A written plan for whichever village it was written for, a home plan in screen points."""
    plan = _EITHER.validate_json(path.read_text(encoding="utf-8"))
    return on_screen(plan) if isinstance(plan, AttackPlan) else plan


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
