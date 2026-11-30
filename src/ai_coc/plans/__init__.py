"""Written-out attack plans, so a tactic can be read, edited and replayed as a file.

`flat` is the one the loop falls back to with no AI and nothing passed in. It
runs against any village and gives a baseline to compare a real plan against.
At home it is a name for `dragon_balloon_top_right.json` (the user, 2026-12-01),
and every plan here is the user's own, so a change to one is asked for first.
"""

from __future__ import annotations

from typing import Annotated
from pathlib import Path

from pydantic import Tag, TypeAdapter, Discriminator

from ai_coc.models import World, NightPlan, AttackPlan

# Beside this module for the same reason as the prompts: PyInstaller lays the
# bundle out as a directory tree, so a path relative to the module finds these
# frozen or not, given the matching `--add-data`.
PLAN_DIR = Path(__file__).parent
# Names that stand for a plan written under another, one file rather than two copies.
ALIASES = {"flat": "dragon_balloon_top_right"}
# The plans here that `--plan` takes by name, each written for the home village
# and some for the builder base too: `flat` is `dragon_balloon_top_right.json`
# at home and `night_flat.json` on the builder base, the per-army plans
# (`<army>_<side>.json`) the home village's alone.
NAMES = tuple(
    sorted(
        {path.stem for path in PLAN_DIR.glob("*.json") if not path.stem.startswith("night_")}
        | set(ALIASES)
    )
)


def both(name: str) -> bool:
    """Whether a plan of `NAMES` is written for the builder base as well as the home village."""
    return (PLAN_DIR / f"night_{name}.json").is_file()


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
    """A written plan for whichever village it was written for, which is what `--plan` takes."""
    return _EITHER.validate_json(path.read_text(encoding="utf-8"))


def named(name: str, world: World) -> AttackPlan | NightPlan:
    """A plan of `NAMES`, in that village's own file; the home village's where it is written for no other."""
    night = world == "night" and both(name)
    return load_any(
        PLAN_DIR / (f"night_{name}.json" if night else f"{ALIASES.get(name, name)}.json")
    )


def called(plan: str, world: World) -> AttackPlan | NightPlan:
    """A plan as `--plan` writes one: one of `NAMES`, read for `world`, or a path."""
    return named(plan, world) if plan in NAMES else load_any(Path(plan))


def flat() -> AttackPlan:
    """The default plan, used when nothing better was supplied."""
    return load(PLAN_DIR / f"{ALIASES['flat']}.json")


def no_lattice() -> AttackPlan:
    """What a battle plays when a plan names tiles and its lattice will not fit: written in screen points."""
    return load(PLAN_DIR / "dragon_balloon_top_left.json")


def load_night(path: Path) -> NightPlan:
    """One builder base plan off disk; a handed-in one goes through `load_any`."""
    return NightPlan.model_validate_json(path.read_text(encoding="utf-8"))


def night_flat() -> NightPlan:
    """The builder base's own flat plan, which is the same flank and no spells.

    Its whole tactic is the drop line, because that mode has nothing else to
    decide: no spells to place and no ability moment to pick, since the machine
    recharges instead of firing once. So this is a shorter document than
    the home village's rather than a poorer one.
    """
    return load_night(PLAN_DIR / "night_flat.json")
