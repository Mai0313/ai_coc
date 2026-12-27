from __future__ import annotations

import re
import math
import shutil
from typing import TYPE_CHECKING, Any, Literal
import hashlib
import logging
from pathlib import Path
from datetime import UTC, datetime, timedelta
from functools import cached_property
import threading

from pydantic import (
    Field,
    BaseModel,
    JsonValue,
    RootModel,
    ConfigDict,
    PrivateAttr,
    AliasChoices,
    SerializerFunctionWrapHandler,
    computed_field,
    field_validator,
    model_validator,
    model_serializer,
)
from pydantic.json_schema import SkipJsonSchema

from .constants import (
    LOG_DIR,
    DECISION_MODEL,
    DEFAULT_ADB_HOST,
    DEFAULT_DAY_PLAN,
    DEFAULT_NIGHT_PLAN,
    DEFAULT_GEMINI_MODEL,
    FRAME_RETENTION_DAYS,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    # Only `FrameLog`'s private attribute names it, which pydantic never
    # resolves, and `adb.py` imports this module.
    from ai_coc.adapters.adb import AdbController  # noqa: TC004

logger = logging.getLogger(__name__)

# Village JSON and the MuMu CLI both gain fields between game and emulator
# releases. Models that mirror them allow extras so an unknown field is
# preserved instead of failing the import.
TOLERANT = ConfigDict(extra="allow")


def tolerant_int(value: Any, default: int | None = None) -> int | None:  # noqa: ANN401 - arbitrary external JSON value
    """Read an integer out of a payload that may hold a string, a null or junk."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class AdbEndpoint(BaseModel):
    """One emulator's ADB address; MuMu gives every instance its own port."""

    model_config = ConfigDict(frozen=True)

    host: str = DEFAULT_ADB_HOST
    port: int = 0

    @property
    def serial(self) -> str:
        return f"{self.host}:{self.port}"

    @property
    def ready(self) -> bool:
        """MuMu reports port 0 until the instance's ADB bridge is listening."""
        return self.port > 0

    @classmethod
    def parse(cls, serial: str) -> AdbEndpoint:
        """`host:port`, or adb's own `emulator-<console port>`, whose ADB port is the next one up.

        So LDPlayer's `emulator-5554` and `127.0.0.1:5555` are the same instance,
        which is how the adb server lists them side by side.
        """
        serial = serial.strip()
        if serial.startswith("emulator-") and serial[9:].isdigit():
            return cls(port=int(serial[9:]) + 1)
        host, _, port = serial.rpartition(":")
        return cls(host=host or DEFAULT_ADB_HOST, port=int(port) if port.isdigit() else 0)


# The middle of the battle map at the camera every attack opens on. It lives
# here because `MapSurvey` fits a diamond around it and `parsers.boundary` reads
# rays out of it, and one of the two would otherwise be importing the other.
DEFAULT_MAP_CENTRE = (800, 400)


class MapFrame(BaseModel):
    """The battle map's diamond in screen pixels, at the camera a battle opens on.

    Calibrated against live frames rather than detected from them: a village
    theme repaints the ground the map's edge runs along, so anything reading that
    edge by colour or brightness falls over on the next theme, while the camera
    itself does not move. The figures are good to about 20 px, which is enough
    for the one thing this is load-bearing for — keeping a drop that is being
    pushed away from the village from being pushed off the map — and not yet
    enough for anything that needs a particular tile to be hit.
    """

    model_config = ConfigDict(frozen=True)

    centre: tuple[int, int]
    half_width: int
    half_height: int

    def contains(self, point: tuple[int, int]) -> bool:
        return (
            abs(point[0] - self.centre[0]) / self.half_width
            + abs(point[1] - self.centre[1]) / self.half_height
        ) <= 1

    def clamp(self, point: tuple[int, int]) -> tuple[int, int]:
        """Pull a point back onto the map along the line from the middle.

        A rectangle cannot do this: the map is a diamond, so a rectangle's own
        corners are off the map entirely, and a drop pushed into one lands
        nowhere the game will accept it.
        """
        dx = (point[0] - self.centre[0]) / self.half_width
        dy = (point[1] - self.centre[1]) / self.half_height
        span = abs(dx) + abs(dy)
        if span <= 1:
            return point
        # Truncated rather than rounded, which moves each offset towards the
        # middle: rounding outwards leaves the result a pixel over the edge and
        # failing `contains`, which is a trap for anyone who checks it later.
        return (
            self.centre[0] + int(dx / span * self.half_width),
            self.centre[1] + int(dy / span * self.half_height),
        )


class DisplayTarget(BaseModel):
    """The display one package's window sits on.

    MuMu runs several Android displays and keeps display 0 on its own launcher, so
    every capture and every input has to name the one holding the game. The two ids
    travel together because the numbering schemes differ: `screencap -d` takes the
    physical id, `input -d` the logical one.
    """

    model_config = ConfigDict(frozen=True)

    logical_id: str
    physical_id: str


class TouchNode(BaseModel):
    """What a gesture written straight to one multi-touch input node has to match.

    `swapped` is whether the node's x range is the screen's short side, which
    MuMu's is and LDPlayer's is not. `pressure` is whether the node reports
    `ABS_MT_PRESSURE` with any range: Android then reads a finger that never set
    it as zero pressure, a hover rather than a touch, and the game ignores it —
    observed on LDPlayer (0 to 2), a tap written to the node that did nothing
    until it carried one. MuMu's node lists the axis with a range of 0 to 0 and
    takes a finger without it, so a range of nothing counts as no axis. A gesture
    missing it went unnoticed only while a real mouse click had left a pressure
    behind, so a pinch that works right after someone clicked in the emulator
    proves nothing about this.
    """

    model_config = ConfigDict(frozen=True)

    swapped: bool
    pressure: bool


class MuMuInstanceInfo(BaseModel):
    """One entry of `mumu-cli info --vmindex all`."""

    model_config = TOLERANT

    index: int
    android_version: str = "unknown"
    adb_host_ip: str = DEFAULT_ADB_HOST
    adb_port: int = 0
    is_process_started: bool = False
    is_android_started: bool = False
    pid: int = 0
    main_wnd: str = "0"
    render_wnd: str = "0"

    @field_validator("adb_port", "pid", mode="before")
    @classmethod
    def _tolerant_int(cls, value: Any) -> int:  # noqa: ANN401 - arbitrary CLI JSON value
        return tolerant_int(value, 0) or 0

    @property
    def endpoint(self) -> AdbEndpoint:
        return AdbEndpoint(host=self.adb_host_ip, port=self.adb_port)

    def hwnd(self, field: str) -> int:
        value = str(getattr(self, field, "0")) or "0"
        try:
            return int(value, 16)
        except ValueError:
            return 0


class MuMuInstanceTable(RootModel[dict[str, Any]]):
    """`info --vmindex all` keyed by instance index, alongside CLI status fields."""

    def instances(self) -> list[MuMuInstanceInfo]:
        return [
            MuMuInstanceInfo.model_validate(value)
            for value in self.root.values()
            if isinstance(value, dict) and "index" in value
        ]


class MuMuCliResult(BaseModel):
    """What a `control` command answers; validating it proves the CLI replied."""

    model_config = TOLERANT


class LDPlayerInstanceInfo(BaseModel):
    """One line of `ldconsole list2`.

    Positional and comma-separated: index, title, top window, render window,
    where Android is, the player's pid (-1 when down), the VM's pid, then width,
    height and dpi. Android is 0 while the instance is down, 2 while it boots
    and 1 once it is up: watched through a reboot, 0 for two seconds, 2 for ten,
    then 1.
    """

    index: int
    title: str
    top_hwnd: int
    bind_hwnd: int
    android: int
    pid: int
    vbox_pid: int
    width: int
    height: int
    dpi: int

    @classmethod
    def parse(cls, line: str) -> LDPlayerInstanceInfo:
        # The title is the one field a user types, so a comma in it is taken
        # back into the title rather than shifting every field after it.
        index, *title, top, bind, android, pid, vbox, width, height, dpi = line.split(",")
        return cls.model_validate({
            "index": index,
            "title": ",".join(title),
            "top_hwnd": top,
            "bind_hwnd": bind,
            "android": android,
            "pid": pid,
            "vbox_pid": vbox,
            "width": width,
            "height": height,
            "dpi": dpi,
        })

    @property
    def android_started(self) -> bool:
        return self.android == 1


class EmulatorInstance(BaseModel):
    model_config = ConfigDict(frozen=True)

    index: int
    android_version: str
    adb_serial: str
    process_started: bool
    android_started: bool
    pid: int
    main_hwnd: int
    render_hwnd: int
    resolution: str = "unknown"
    dpi: str = "unknown"
    coc_running: bool = False

    @property
    def endpoint(self) -> AdbEndpoint:
        return AdbEndpoint.parse(self.adb_serial)


class NextUpgrade(BaseModel):
    """The next upgrade a row of an export could start, at the game's list price.

    `cost` and `time` are the tables' `GameLevel` for that level: the gold pass
    and events discount upgrades, so what the build panel asks can be less, and
    they rank one upgrade against another rather than say what one will cost.
    `time` is None where the table writes none (hero equipment).
    """

    model_config = ConfigDict(frozen=True)

    lvl: int
    cost: dict[str, int]
    time: int | None = None


class ExportRow(BaseModel):
    """One row of a village export: every key the game wrote, and what its tables add to it.

    The game's own keys stay as it wrote them, the undeclared ones (`types`,
    `gear_up`, whatever a release adds) as extras. **A row
    writes back only the fields set on it**, so a key the game left out stays
    out and an added one is there only where it applies: `next` is null past
    the last level and absent where the table prices nothing (helpers). `role` is whose slot upgrading the row takes
    (`parsers.village.ROLES`), `limited_lvl` the highest level the village's
    halls allow, and `done_at` and `ready_at` the instants its `timer` and
    `helper_cooldown` run out, speed-ups and a working helper included. A
    helper's row carries the slot it speeds (`speeds`) and the extra seconds
    of work per second its level adds there (`multiplier`), so a saved export
    times a job without the tables.
    """

    model_config = TOLERANT

    data: int = Field(validation_alias=AliasChoices("data", "data_id", "id"))
    lvl: int | None = Field(default=None, validation_alias=AliasChoices("lvl", "level"))
    cnt: int | None = Field(default=None, validation_alias=AliasChoices("cnt", "count"))
    # Seconds still to run at normal speed, on a row being upgraded.
    timer: int | None = None
    # True on the job an event's goblin builder or researcher is doing, whose
    # slot goes away when the job is done.
    extra: bool | None = None
    # Seconds until a helper can be sent again, written only while it cools down.
    helper_cooldown: int | None = None
    # Seconds a helper still works on this job, written only while one does.
    helper_timer: int | None = None
    # True on the job a helper was sent to with 將被指派直到升級完成 ticked; it
    # stays on the row after the job is done.
    helper_recurrent: bool | None = None
    zh: str | None = None
    en: str | None = None
    role: UpgradeRole | None = None
    speeds: UpgradeRole | None = None
    multiplier: int | None = None
    max_lvl: int | None = None
    limited_lvl: int | None = None
    next: NextUpgrade | None = None
    done_at: str | None = None
    ready_at: str | None = None

    @field_validator("lvl", "cnt", mode="before")
    @classmethod
    def _tolerant(cls, value: Any) -> int | None:  # noqa: ANN401 - arbitrary JSON value
        return tolerant_int(value)

    @model_serializer(mode="wrap")
    def _as_set(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        written = handler(self)
        return {
            key: value
            for key, value in written.items()
            if key in self.model_fields_set or key not in type(self).model_fields
        }


def _absent(value: int | None) -> bool:
    return value is None


class Boosts(BaseModel):
    """The export's `boosts`: seconds left on each speed-up that is running.

    A key is there only while its speed-up runs, so a missing one is a potion
    not drunk rather than a zero, and the file keeps writing them that way.
    `clocktower_cooldown` is the one that is not a speed-up: it is how long
    until the builder base's clock tower can be started again. Keys the game
    adds later survive as extras.
    """

    model_config = TOLERANT

    builder_boost: int | None = Field(default=None, exclude_if=_absent)
    builder_consumable: int | None = Field(default=None, exclude_if=_absent)
    lab_boost: int | None = Field(default=None, exclude_if=_absent)
    lab_consumable: int | None = Field(default=None, exclude_if=_absent)
    pet_boost: int | None = Field(default=None, exclude_if=_absent)
    clocktower_boost: int | None = Field(default=None, exclude_if=_absent)
    clocktower_cooldown: int | None = Field(default=None, exclude_if=_absent)


class VillageDocument(BaseModel):
    """A Village JSON export; sections the game adds later survive as extras."""

    model_config = TOLERANT

    tag: str = Field(default="UNKNOWN", validation_alias=AliasChoices("tag", "player_tag"))
    # Declared rather than left in the extras because both are read: the game's
    # own export time is what says a payload is this export and not the last
    # one, and the boosts are the only counters that belong to no section.
    timestamp: int | None = None
    boosts: Boosts = Field(default_factory=Boosts)

    @field_validator("tag", mode="before")
    @classmethod
    def _clean_tag(cls, value: Any) -> str:  # noqa: ANN401 - arbitrary JSON value
        return str(value or "").strip() or "UNKNOWN"

    def sections(self) -> list[str]:
        """Every key holding a list of entities, which is what a section is."""
        return [key for key, value in (self.model_extra or {}).items() if isinstance(value, list)]

    def entries(self, section: str) -> list[ExportRow]:
        """Rows of one section; a row without a usable data_id is skipped, not fatal.

        A row is usually an object, but `skins` and `house_parts` are written as
        bare data_ids — so a plain number is one too, rather than something to
        skip.
        """
        values = (self.model_extra or {}).get(section)
        if not isinstance(values, list):
            return []
        rows: list[ExportRow] = []
        for item in values:
            row = {"data": item} if isinstance(item, int) else item
            if not isinstance(row, dict):
                continue
            try:
                rows.append(ExportRow.model_validate(row))
            except ValueError:
                continue
        return rows


# How one `export` ended. `read_back` is `--last`, off the disk without touching
# the emulator, and it is a success rather than a lesser one. The four in the
# middle are the walk through the settings menus, one per step, because a menu
# that did not open and a copy the clipboard never received send whoever is
# reading to different places.
ExportOutcome = Literal[
    "exported",
    "read_back",
    "never_exported",
    "wrong_format",
    "no_village",
    "settings_shut",
    "more_settings_shut",
    "row_not_found",
    "nothing_copied",
    "not_an_export",
]


class VillageExport(BaseModel):
    """One file in `account_json/`: the game's village export merged with the game's own tables.

    `day` and `night` hold the game's sections by name, a builder base one
    without its trailing `2`; the decorations, obstacles, house parts, skins and
    sceneries are left out (the user's call). `timestamp` is the game's own
    export time, this machine's where the game wrote none, and `exported_at`
    the same instant on the local clock. `halls` is the village's level of
    each hall it has, `game_version` the version of the tables merged in, and
    both are empty, with no names, levels or prices on any row, for an export
    saved when no tables could be had. Required `day` and `night` are what
    tell this from a file saved in the shape before (`LegacyExport`).
    """

    tag: str
    exported_at: str
    timestamp: int
    game_version: str | None = None
    halls: dict[Hall, int] = Field(default_factory=dict)
    boosts: Boosts = Field(default_factory=Boosts)
    # None for a builder base with no clock tower, or one being upgraded.
    clock_tower_ready_at: str | None = None
    day: dict[str, list[ExportRow]]
    night: dict[str, list[ExportRow]]

    def rows(self) -> Iterator[tuple[World, str, ExportRow]]:
        """Every row with the village and section it sits in."""
        for world, sections in (("day", self.day), ("night", self.night)):
            for section, rows in sections.items():
                for row in rows:
                    yield world, section, row


class ExportReport(BaseModel):
    """What `ai_coc export` answers, and `status`'s walk through the same menus: how it ended and the export it took."""

    outcome: ExportOutcome
    export: VillageExport | None = None


class LegacyRow(BaseModel):
    """One row of a file saved before the merge, as `parsers.village.from_legacy` reads it back.

    `name` was the community table's, which nothing reads any more; every
    other field the game wrote is an extra, under the name the game gave it.
    """

    model_config = TOLERANT

    data_id: int
    level: int | None = None
    count: int = 1
    section: str
    name: str | None = None


class LegacyExport(BaseModel):
    """A file saved in `account_json/` before the merge: every section's rows in one list."""

    model_config = TOLERANT

    tag: str
    exported_at: str
    timestamp: int | None = None
    boosts: Boosts = Field(default_factory=Boosts)
    entities: list[LegacyRow]


class LootOffer(BaseModel):
    """The lootable resources a scouted opponent shows, read off the screenshot."""

    model_config = ConfigDict(frozen=True)

    gold: int
    elixir: int
    dark: int


class LootThresholds(BaseModel):
    """The minimum loot an opponent has to carry to be worth attacking."""

    model_config = ConfigDict(frozen=True)

    min_gold: int = 0
    min_elixir: int = 0
    min_dark: int = 0

    def accepts(self, offer: LootOffer) -> bool:
        """Every threshold has to be met; a resource that does not matter is left at 0."""
        return (
            offer.gold >= self.min_gold
            and offer.elixir >= self.min_elixir
            and offer.dark >= self.min_dark
        )

    def without_full(
        self, capacity: StorageCapacity, stock: VillageStock | None, percent: int
    ) -> LootThresholds:
        """These minimums with the one on every storage past `percent` of its ceiling taken out.

        Loot a full storage cannot take is thrown away, so holding an opponent
        to it only skips the ones carrying what the village is still short of.
        A storage with no ceiling read, an unread stock and a `percent` of 0
        change nothing, the same way they never stand a run down.
        """
        if stock is None or not percent:
            return self
        return self.model_copy(
            update={
                f"min_{name}": 0
                for name in ("gold", "elixir", "dark")
                if (ceiling := getattr(capacity, name))
                and getattr(stock, name) * 100 >= ceiling * percent
            }
        )


class LootOverrides(BaseModel):
    """The minimums one run was told to use in place of the configured ones.

    None and 0 mean different things here, and the difference is the whole
    point: an omitted flag leaves the configured threshold alone, while a flag
    passed as zero deliberately takes that threshold out, which is how a run
    being studied gets back to attacking the first opponent it is shown.
    """

    model_config = ConfigDict(frozen=True)

    min_gold: int | None = None
    min_elixir: int | None = None
    min_dark: int | None = None

    def over(self, base: LootThresholds) -> LootThresholds:
        return base.model_copy(update=self.model_dump(exclude_none=True))


class VillageStock(BaseModel):
    """What the village itself is holding, read off the home screen's storage bars.

    The same three resources as `LootOffer` and deliberately not the same type:
    one is what an opponent is carrying and the other is what we already have,
    and nothing in the loop wants to mix them up.
    """

    model_config = ConfigDict(frozen=True)

    gold: int
    elixir: int
    dark: int


class StorageCapacity(BaseModel):
    """How much each storage holds when it is full, read off the bar's own tooltip.

    None for a resource whose ceiling nobody could read, which is the honest
    answer in two different situations and wants the same treatment in both: the
    builder base has no dark elixir bar to tap at all, and a tooltip the game did
    not open reads as nothing rather than as a number. Either way that resource
    is left out of the comparison, because a ceiling nobody knows is one nothing
    can be judged against.
    """

    model_config = ConfigDict(frozen=True)

    gold: int | None = None
    elixir: int | None = None
    dark: int | None = None

    def full(self, stock: VillageStock, percent: int) -> list[str] | None:
        """Every storage that has a ceiling, named, once they have **all** filled past it.

        None while any of them is still short, which is what the caller keeps
        farming on, and None for a `percent` of 0, which is how a run is told to
        farm without ever standing itself down.

        **All rather than any**, which is a change from how this started. The
        first version stopped on the first storage to fill, reasoning that loot
        past a full one is thrown away on collection — true, but it prices the
        search fee against one resource when a battle brings home three. A
        village whose elixir is at the ceiling still has room for gold, and one
        more round costs the fee either way.

        **A share of the real ceiling rather than a written-down number**, which
        is what the two villages can now share one setting for. The numbers used
        to be typed in per village and went stale on their own: measured on a
        live village whose elixir cap had grown to 21.5M against a configured
        limit of 20M, the run stood down at every check with five million of gold
        room unused, and no amount of farming could ever fill it. The same day
        the builder base was configured at 2M against a real 2 450 000 elixir
        ceiling, standing its runs down 18% early.
        """
        watched = [
            (name, ceiling, held)
            for name, ceiling, held in (
                ("金幣", self.gold, stock.gold),
                ("聖水", self.elixir, stock.elixir),
                ("黑水", self.dark, stock.dark),
            )
            if ceiling
        ]
        if not percent or not watched:
            return None
        if any(held * 100 < ceiling * percent for _, ceiling, held in watched):
            return None
        return [name for name, _, _ in watched]


class ProbeRay(BaseModel):
    """What one ray of a boundary survey found, against where the field model's refused ground ended.

    Two drops per ray, one either side of the predicted line. The one inside is
    expected to be refused and the one outside accepted; anything else is the
    model disagreeing with the game, which is the whole reason to run this.
    """

    model_config = ConfigDict(frozen=True)

    degrees: float
    predicted: int
    inside_refused: bool
    outside_refused: bool

    @property
    def agrees(self) -> bool:
        return self.inside_refused and not self.outside_refused


# How a survey ended. Both measure the home village's battlefield and nothing
# here sails, so `on_night` is the game standing on the other village and
# nothing measured at all — which an empty list of rays could not say apart
# from a survey that ran and found nothing.
SurveyOutcome = Literal["surveyed", "on_night"]


class BoundarySurvey(BaseModel):
    """A whole survey, and how much of it the field model got right."""

    rays: list[ProbeRay] = Field(default_factory=list)
    unread: list[float] = Field(default_factory=list)
    outcome: SurveyOutcome

    @property
    def agreement(self) -> str:
        agreed = sum(ray.agrees for ray in self.rays)
        return f"{agreed}/{len(self.rays)} rays agreed, {len(self.unread)} unread"


class MapEdge(BaseModel):
    """The furthest out a drop was accepted along one ray, against the model's guess.

    `reached` is None where the ray was accepted at the very first probe, which
    means the screen ran out before the map did: that ray measures the playfield
    edge, not the map, and says nothing about the diamond.
    """

    model_config = ConfigDict(frozen=True)

    degrees: float
    reached: int | None
    predicted: int


class MapSurvey(BaseModel):
    """Where the game really stopped taking drops, and what a diamond fitted to it looks like.

    `DEPLOY_BOUND` was calibrated by eye against an assumed centre, which is
    exactly the sort of number that cannot be argued with from a screenshot. This
    is how to argue with it: drop troops inwards along each ray until one lands.

    The first live survey came back with every ray unmeasured, and that is a
    result rather than a failure: the game took the very first probe on all six,
    so the screen runs out before the map does and the diamond cannot be seen
    from inside it. What it does give is a lower bound, which was enough to show
    the old constant clamping drops the game would have accepted.
    """

    edges: list[MapEdge] = Field(default_factory=list)
    outcome: SurveyOutcome

    @property
    def summary(self) -> str:
        measured = [edge for edge in self.edges if edge.reached is not None]
        if not measured:
            return f"{len(self.edges)} ray(s) accepted at the screen edge; the map reaches past it"
        return f"{len(measured)} of {len(self.edges)} ray(s) found the map edge -> {self.fitted}"

    @property
    def fitted(self) -> MapFrame | None:
        """The diamond whose edge best matches every ray that measured one."""
        measured = [
            (math.radians(edge.degrees), edge.reached)
            for edge in self.edges
            if edge.reached is not None
        ]
        if len(measured) < 3:
            return None
        # |dx|/half_width + |dy|/half_height == 1 on the edge, so each ray gives
        # one linear equation in 1/half_width and 1/half_height. Two unknowns and
        # more equations than that, solved by least squares in closed form.
        rows = [(abs(math.cos(a)) * r, abs(math.sin(a)) * r) for a, r in measured]
        sxx = sum(x * x for x, _ in rows)
        syy = sum(y * y for _, y in rows)
        sxy = sum(x * y for x, y in rows)
        sx = sum(x for x, _ in rows)
        sy = sum(y for _, y in rows)
        determinant = sxx * syy - sxy * sxy
        if not determinant:
            return None
        across = (sx * syy - sy * sxy) / determinant
        down = (sy * sxx - sx * sxy) / determinant
        if across <= 0 or down <= 0:
            return None
        return MapFrame(
            centre=DEFAULT_MAP_CENTRE, half_width=round(1 / across), half_height=round(1 / down)
        )


class ScoutView(BaseModel):
    """What the opponent screen offers, and whether it can still be skipped.

    The loot panel stays on screen once the battle starts, so `can_skip` is what
    separates the 30-second scout window from a battle already under way.
    """

    model_config = ConfigDict(frozen=True)

    loot: LootOffer
    can_skip: bool


class ScreenPoint(BaseModel):
    """A spot on the battle screen, as the percentages every model answers in."""

    model_config = ConfigDict(frozen=True)

    x_pct: float = Field(ge=0, le=100)
    # A plan written in tiles can name a point above the screen as the battle
    # opens, which the loop's camera drag brings into view (`plans.on_screen`).
    y_pct: float = Field(ge=-20, le=100)

    def pixels(self) -> tuple[int, int]:
        return round(self.x_pct * 16), round(self.y_pct * 9)


# The home village map in tiles, and how far in from its edge the buildable
# square starts: the default lawn's smooth checker begins on line 3 and ends on
# line 47 of the fitted lattice on every frame of it looked at, and Wei's dark
# floor's border runs along line 50.
MAP_TILES = 50
BUILD_INSET = 3
# The builder base's map in tiles: the inner ground coc-vision's night field
# model marks (`inner_tiles` in its label file), the lighter diamond the base
# stands in. A drop outside it is taken onto its nearest edge.
NIGHT_TILES = 34
# The map's four edges as `attack-plans` names them: A the top-left (j 0), B the
# top-right (i 50), C the bottom-left (i 0) and D the bottom-right (j 50); on
# the builder base i and j run to 34.
MapSide = Literal["A", "B", "C", "D"]


def side_tile(
    side: MapSide, depth: float, along: float, tiles: int = MAP_TILES
) -> tuple[float, float]:
    """The tile (i, j) `depth` tiles in from one edge of a `tiles`-tile map and `along` it, counted as that edge's own i or j."""
    return {
        "A": (along, depth),
        "B": (tiles - depth, along),
        "C": (depth, along),
        "D": (along, tiles - depth),
    }[side]


class TilePoint(BaseModel):
    """A spot on a village's map by tile, which the attack loop turns into a tap on each battle's own lattice.

    i runs from the bottom-left edge (0) to the top-right one (50 at home, 34
    on the builder base) and j from the top-left edge (0) to the bottom-right
    one; a fraction lands inside a tile. Only a written plan carries one:
    Gemini's schema leaves it out.
    """

    model_config = ConfigDict(frozen=True)

    i: float = Field(ge=0, le=MAP_TILES)
    j: float = Field(ge=0, le=MAP_TILES)

    def sides(self, tiles: int = MAP_TILES) -> list[MapSide]:
        """The edges of a `tiles`-tile map this tile lies on: none inside it, two at a corner."""
        on: list[tuple[MapSide, bool]] = [
            ("A", self.j == 0),
            ("B", self.i == tiles),
            ("C", self.i == 0),
            ("D", self.j == tiles),
        ]
        return [side for side, yes in on if yes]


def edge_span(ends: Sequence[ScreenPoint | TilePoint], tiles: int) -> TileSpan | None:
    """The stretch of one edge of a `tiles`-tile map a troop line's two ends name by tile; None where they are screen points.

    Raises where they name tiles but not two apart on one edge, or mix a tile with a screen point.
    """
    named = [point for point in ends if isinstance(point, TilePoint)]
    if not named:
        return None
    if len(named) != 2 or len(ends) != 2:
        raise ValueError("a troop line that names tiles names exactly two")
    one, two = named
    shared = [side for side in one.sides(tiles) if side in two.sides(tiles)]
    if not shared or one == two or max(one.i, one.j, two.i, two.j) > tiles:
        raise ValueError(f"a troop line's two tiles lie apart on one edge of the {tiles}-tile map")
    start, end = ((p.j if shared[0] in ("B", "C") else p.i) for p in (one, two))
    return TileSpan(side=shared[0], start=start, end=end)


class TileSpan(BaseModel):
    """The stretch of one map edge a tile plan's troops go along, as that edge's own i or j."""

    model_config = ConfigDict(frozen=True)

    side: MapSide
    start: float
    end: float


HeroKind = Literal["king", "queen", "warden", "champion", "minion_prince", "duke", "unknown"]

# What Gemini accepts for `generation_config.thinking_level`, cheapest first.
# Every call this application makes is a screen read against a fixed prompt, so
# the thinking budget buys latency rather than a better answer. It is a setting
# because a model that refuses the level, or a prompt that turns out to want the
# reasoning, should be an edit to the settings file away from working rather
# than a release away.
ThinkingLevel = Literal["minimal", "low", "medium", "high"]
DEFAULT_THINKING_LEVEL: ThinkingLevel = "low"


class BattleRow(BaseModel):
    """Which card on the army row is which, once the row has been read.

    The classification costs a decode of the frame and every step of a tactic
    needs it, so it is done once and carried rather than asked for again per
    step. Cards are the x of their own centre, which is how everything else in
    the loop addresses them.
    """

    model_config = ConfigDict(frozen=True)

    troops: list[int]
    # Empty on an army carrying no siege machine, which is what the plan having
    # no `siege` step says. Nothing on the row can tell a machine from a hero —
    # neither carries an `xN` and both sit in the same group — and the health
    # bar cannot either, because the game draws one over a machine as readily.
    machine: list[int]
    heroes: list[int]
    rages: list[int]
    freezes: list[int]
    # How many bottles the rage cards hold between them, which is what caps the
    # points a tactic may name: `_cast` cycles back over its targets, so asking
    # for more spots than there are bottles stacks two on one patch of ground.
    rage_count: int
    # The same count for the freeze cards, and it is a count of bottles rather
    # than of cards for the reason `rage_count` is. Slicing the freeze points to
    # the number of *cards* is what the loop used to do, and one card holds
    # three bottles: the planner was asked for three points, two were thrown
    # away, and `_cast` then put all three bottles on the one that survived —
    # which is one spell's worth of effect for the whole cargo. Measured over a
    # day of recorded farming, `held 3, tapped 4` on 65 rounds against a tactic
    # line reading `freeze x3` on every one of them.
    freeze_count: int
    # The frame the row was read off. It travels with the classification
    # because everything downstream that reads a card — `card_count` for how
    # many taps it takes, `_cast` for the same — has to read the *opening*
    # frame rather than one taken mid-battle, where the counts have moved.
    frame: bytes


class AttackStep(BaseModel):
    """One move of a tactic, played in the order it is written.

    **A tactic is a sequence, not a set of lists with clocks beside them.** It
    used to be the second: a drop line, a bag of rage points with one delay, a
    bag of freeze points with another, and a hero list with a delay each — while
    the loop imposed a fixed order on top, siege then troops then heroes then
    everything on a clock. Two costs came out of that shape and neither could be
    fixed inside it.

    The delays were measured from the attack opening, but nothing the planner
    can see says when that was: the loop's own idea of it moves with how long
    Gemini took to answer and how long the boundary took to read. Measured over
    23 recorded rounds, the gap the numbers were really about — troops down to
    rage cast — ran from 3.0 to 10.8 seconds while the planner asked for the
    same 14 every time. And the fixed order made a spell wait out the heroes,
    which a rage has no reason to: it covers the troops, and they are already
    walking.

    Written as steps, both go away. `wait` is a step like any other, counted
    from the previous move actually finishing, so nothing upstream of the first
    tap can move it. Anything can be interleaved with anything: troops, a rage,
    then the rest of the heroes is just three lines in a list.

    **Every field is required**, which is the lesson the old plan's optional
    fields taught: a field with a default is optional in the JSON schema and
    Gemini leaves those out. So a step that does not need one says so rather
    than omitting it — `who` is `unknown` outside `hero` and `ability`, `at` is
    empty for `ability` and `wait`, and `seconds` is 0 for everything but
    `wait`.
    """

    model_config = ConfigDict(frozen=True)

    act: Literal["siege", "troops", "hero", "ability", "rage", "haste", "freeze", "wait"]
    # Which hero this is about, for `hero` and `ability`. The loop matches it
    # against the row left to right, so a kind naming no card on the row is a
    # step that gets skipped rather than one that shifts everything after it.
    who: HeroKind
    # Whatever points the act needs: one for `siege` and `hero`, the two ends of
    # the drop line for `troops`, one per bottle for `rage` and `freeze`, none
    # for `ability` and `wait`. A written plan may name tiles instead; a
    # `troops` step's two tiles then lie on one edge of the map and name the
    # stretch of it the loop lays the line along (`AttackPlan.tile_span`).
    at: list[ScreenPoint | SkipJsonSchema[TilePoint]]
    # How long `wait` holds, from the previous move finishing rather than from
    # any absolute moment. What the loop spent getting here is already spent, so
    # counting from the opening would hand the difference to the battle.
    seconds: int = Field(ge=0, le=180)


class GeminiSetting(BaseModel):
    """Which model to send one kind of call to, and how to reach it."""

    model: str = DEFAULT_GEMINI_MODEL
    base_url: str = ""
    # Beside `base_url` rather than shared by every tier, because a tier pointed
    # at a proxy needs that proxy's key. In plain text, because an OS key store
    # tied the app to one OS.
    api_key: str = ""
    thinking_level: ThinkingLevel = DEFAULT_THINKING_LEVEL


class DecisionSetting(BaseModel):
    """The Decisions API's tier, which takes no thinking level."""

    model: str = DECISION_MODEL
    base_url: str = ""
    api_key: str = ""


class GeminiSettings(BaseModel):
    """The tier this application sends work to, by what the work is.

    `main` answers once per battle (each builder base stage on its own)
    against a whole screenshot — the attack plan on either village — so
    nothing there is racing anything and the better model is simply the
    right one.

    `decision` is what `ai_coc decision` puts its yes/no question to, the
    Decisions API, while that command is on trial. A blank `base_url` or
    `api_key` there is `main`'s.

    Named for the role rather than for the product: a key called `flash` holding
    `gemini-4-pro` is a lie the file keeps telling, and this project already has
    a scar from a settings key that outlived what it configured.
    """

    main: GeminiSetting = GeminiSetting()
    decision: DecisionSetting = DecisionSetting()


class PlanSettings(BaseModel):
    """Which plan each village attacks with unless `attack --plan` says otherwise.

    A value is the name of a plan file shipped in `plans/` (with or without
    `.json`), else the path of a plan JSON, or `ai` to ask Gemini each battle.
    The defaults are the plans to farm with.
    """

    day: str = DEFAULT_DAY_PLAN
    night: str = DEFAULT_NIGHT_PLAN


class AppConfig(BaseModel):
    """Everything a run reads from the settings file."""

    # The defaults are the ones to farm with, not the field defaults
    # underneath them. `LootThresholds()` means "take anything", which
    # is the right neutral value for a model and the wrong one to farm with — and
    # it was only ever reached by a caller that had no way of asking the user.
    thresholds: LootThresholds = LootThresholds(
        min_gold=500_000, min_elixir=500_000, min_dark=5_000
    )
    # How full every storage has to be before a run stands itself down, as a
    # share of what that storage actually holds; 0 never stands one down.
    #
    # **One number for both villages, because it is a share rather than an
    # amount.** This used to be six: three ceilings for the home village and
    # three for the builder base, whose storages are a different size. Both sets
    # were somebody's typed-in guess and both went stale on their own — the home
    # village's cap grew past its configured 20M, and the builder base's real
    # elixir ceiling turned out to be 2 450 000 against the 2M written here.
    #
    # **The capacity is written on the bar, if you tap it**, which is what makes
    # the share enough: the game answers with 最大儲存量 in a tooltip, and
    # `storage_capacity` reads it. A percentage is also the only form of this
    # setting that means the same thing in a village at town hall 8 and at 15.
    stop_at: int = 90
    # No ability or spell timings here any more. They were a table of per-hero
    # constants a user could edit, and editing them meant guessing how long an
    # army takes to walk across a village nobody had looked at — which is the
    # planner's job, done with the village on screen. They live on `AttackPlan`
    # now, so a tactic is one document rather than points here and a clock there.
    # Which emulator instance every command drives, by its ADB serial:
    # `127.0.0.1:16384` or `emulator-5554`, whichever form `adb devices` shows.
    # Empty until the first run, which takes the instance running the game —
    # MuMu's first where both are — and writes its serial here. A serial rather
    # than an emulator name and an index, because it is what `adb devices`
    # shows, and each emulator fixes its instances' ports by index anyway.
    adb_serial: str = ""
    # Nested rather than three more flat keys, and it earns that twice over. At
    # the top level `model` would sit beside `adb_serial` with nothing saying
    # which subsystem it belongs to, and that only gets worse as tiers are added.
    # More usefully, a tier *is* a `GeminiSetting`, so building a client stopped
    # being four lines of copying one field name onto another.
    gemini: GeminiSettings = GeminiSettings()
    # The tactic each village plays, and the only place a default plan lives.
    plans: PlanSettings = PlanSettings()
    # The base folder every `attack` run keeps its pre-drop battle frames under,
    # for the user's detector dataset: each run writes into
    # `<base>/<YYYYMMDD>_attack_farming/`, dated the local day it starts. None
    # keeps none, so a fresh install writes nothing outside its own logs.
    # `attack --screens` overrides it for one run with the folder as given.
    battle_screens: Path | None = None


class AttackPlan(BaseModel):
    """How to attack one opponent, chosen by reading its scout screen.

    The drop line comes as two free endpoints, because no fixed set of flanks
    survives the range of layouts. `deploy_from` stays underneath it as the
    fallback: a drop has to land outside the deployment boundary, and a named
    side maps onto a line already known to be outside it, which is what the loop
    falls back to when there is no plan or the planned line crosses the village.
    """

    deploy_from: Literal["top_left", "top_right", "bottom_left", "bottom_right"] = "top_left"
    # The tactic itself, in the order it is played. Required, and that is the
    # whole point: with a default it is optional in the JSON schema, and Gemini
    # leaves those out — three runs running once came back with a drop line's
    # start and no end, so the call was paid for and its most important output
    # thrown away every time. A reply that omits this now fails validation,
    # which `_plan` answers by falling back to the village's configured plan rather than by
    # pretending it had one.
    steps: list[AttackStep]
    reason: str = ""

    def acts(self, act: str) -> list[AttackStep]:
        """Every step of one kind, in order, which is how the loop reads the row."""
        return [step for step in self.steps if step.act == act]

    @model_validator(mode="after")
    def _one_edge(self) -> AttackPlan:
        """A `troops` step naming tiles names two, on one edge of the map, apart."""
        for step in self.acts("troops"):
            edge_span(step.at, MAP_TILES)
        return self

    @property
    def tiled(self) -> bool:
        """Whether any step names a tile, which only the battle's own lattice can place."""
        return any(isinstance(point, TilePoint) for step in self.steps for point in step.at)

    @property
    def tile_span(self) -> TileSpan | None:
        """The edge and stretch the first `troops` step names by tile; None where it names screen points."""
        drops = self.acts("troops")
        return edge_span(drops[0].at, MAP_TILES) if drops else None

    # The drop line, under the names the rest of the loop already reads it by.
    # `planned_line`, `deploy_candidates` and `_flank` all take a plan and ask
    # for these two, and they work the same whether the line was a field of its
    # own or the first `troops` step's own pair of ends — which is the whole
    # reason to spell it this way rather than rewrite three call sites that were
    # not what changed. A tactic that never deploys troops has no line, and None
    # is what those callers already answer by falling back to a named flank.
    @property
    def deploy_start(self) -> ScreenPoint | None:
        return self._line[0] if self._line else None

    @property
    def deploy_end(self) -> ScreenPoint | None:
        return self._line[1] if self._line else None

    @property
    def _line(self) -> list[ScreenPoint] | None:
        drops = self.acts("troops")
        if not drops or len(drops[0].at) < 2:
            return None
        ends = [point for point in drops[0].at if isinstance(point, ScreenPoint)]
        return ends if len(ends) == len(drops[0].at) else None


def _bare_line_ends(schema: dict[str, Any]) -> None:
    """Strip the `title` pydantic writes beside `NightPlan`'s line ends; its config says why."""
    for end in ("deploy_start", "deploy_end"):
        del schema["properties"][end]["title"]


class NightPlan(BaseModel):
    """How to attack one builder base opponent: a drop line and where each hero goes.

    Deliberately not an `AttackPlan` with the spell fields left empty. The
    builder base has no spells at all, so `rage_points`, `freeze_points` and
    both of their clocks would be fields nothing could ever fill — and a
    required field a planner cannot answer is how a call gets thrown away.

    It carries no ability timing either, and that is the mode's own rule rather
    than an omission: the builder base's machine recharges its ability for the
    whole battle instead of firing once, so there is no moment to name. The loop
    offers it the tap on every pass and the game takes the ones that are ready.
    """

    # Hiding the tiles leaves the line's two ends a `$ref` with a `title` beside
    # it, a shape no schema Gemini is sent had; dropped, the planner gets the
    # schema it always answered.
    model_config = ConfigDict(json_schema_extra=_bare_line_ends)

    deploy_from: Literal["top_left", "top_right", "bottom_left", "bottom_right"] = "top_left"
    # Required for the reason `AttackPlan`'s are: with a default they are
    # optional in the JSON schema, and a planner that leaves one out has drawn
    # half a line, which is no line.
    #
    # A written plan may name tiles of the 34-tile map instead, as a home
    # village one does: the two ends then lie on one edge and name the stretch
    # of it the loop lays the troops along (`tile_span`). The docstring above
    # is the schema's description Gemini reads, so this stays out of it.
    deploy_start: ScreenPoint | SkipJsonSchema[TilePoint]
    deploy_end: ScreenPoint | SkipJsonSchema[TilePoint]
    # Left to right, matching the cards on the row that carry no `xN` — the
    # machine, and the copter beside it once the base is high enough for one.
    hero_points: list[ScreenPoint | SkipJsonSchema[TilePoint]]
    # How long after the machine lands the troops follow it, in seconds.
    #
    # **The machine goes first here, where the home village's heroes go last**,
    # and this is the number that says how much of a head start it gets. It is
    # the one clock on this plan, and it is on the plan rather than in the code
    # for the reason every other clock moved out of the settings file: what it
    # is really asking is how far the machine has to walk before the troops are
    # worth committing, which is a property of the base in the frame and of
    # nothing else. Required, so a planner cannot quietly leave it out and have
    # the loop fall back to a number nobody chose.
    troops_after: int = Field(ge=0, le=60)
    reason: str = ""

    @model_validator(mode="after")
    def _on_the_map(self) -> NightPlan:
        """A line naming tiles names two apart on one edge of the builder base's map, and every tile lies on that map."""
        edge_span((self.deploy_start, self.deploy_end), NIGHT_TILES)
        if any(
            isinstance(point, TilePoint) and max(point.i, point.j) > NIGHT_TILES
            for point in self.hero_points
        ):
            raise ValueError(f"a machine's tile lies off the {NIGHT_TILES}-tile map")
        return self

    @property
    def tiled(self) -> bool:
        """Whether any point names a tile, which only the battle's own lattice can place."""
        return any(
            isinstance(point, TilePoint)
            for point in (self.deploy_start, self.deploy_end, *self.hero_points)
        )

    @property
    def tile_span(self) -> TileSpan | None:
        """The edge and stretch the line names by tile; None where it names screen points."""
        return edge_span((self.deploy_start, self.deploy_end), NIGHT_TILES)


GridCorner = Literal["top", "right", "bottom", "left"]


class BaseGrid(BaseModel):
    """The diamond a village's refused ground fits in, as its four corners on screen (`parsers.ground.base_grid`).

    It is that ground's bounding box along the map's own two directions, so a
    base that is not square leaves ground inside it: `empty` names the corners
    on screen it does not reach.
    """

    model_config = ConfigDict(frozen=True)

    top: tuple[int, int]
    right: tuple[int, int]
    bottom: tuple[int, int]
    left: tuple[int, int]
    empty: list[GridCorner] = Field(default_factory=list)

    def at(self, across: float, down: float) -> tuple[float, float]:
        """The point `across` of the way from the top corner to the right one and `down` of the way to the left one."""
        return (
            self.top[0]
            + (self.right[0] - self.top[0]) * across
            + (self.left[0] - self.top[0]) * down,
            self.top[1]
            + (self.right[1] - self.top[1]) * across
            + (self.left[1] - self.top[1]) * down,
        )


class PlannedDrop(BaseModel):
    """One step of a plan as it would land on one frame, which is what `ai_coc draw` draws."""

    # `machine` is the builder base's, whose plan has no steps to name it.
    act: Literal["siege", "troops", "hero", "ability", "rage", "haste", "freeze", "machine"]
    who: HeroKind = "unknown"
    # The plan's own clock: every `wait` before this step, added up.
    seconds: int
    # The lines troops are spread along: one at home, a band of them on the builder base.
    lines: list[list[tuple[int, int]]] = Field(default_factory=list)
    # Where each one-off card or bottle lands, a spot twice when two bottles do.
    at: list[tuple[int, int]] = Field(default_factory=list)
    # Spell points of the plan no bottle is known to reach: the row has none
    # left for them, or there is no row to count bottles off.
    unused: list[tuple[int, int]] = Field(default_factory=list)
    # How many cards on the frame's row this step would send; None with no row to count.
    cards: int | None = None


class CardRow(BaseModel):
    """What a frame's card row holds, which is the army a picture of a plan assumes."""

    # Each troop card's count, None where its corner would not read.
    troops: list[int | None]
    # The cards with no count: the siege machine and the heroes at home, the
    # machines still alive on the builder base. Nothing on the row says which
    # hero a card is.
    singles: int
    # Each spell card's bottles, own and donated cards apart as the row has them.
    rages: list[int | None] = Field(default_factory=list)
    freezes: list[int | None] = Field(default_factory=list)


class PlannedTactic(BaseModel):
    """Where a whole plan would land on one frame (`ui.attack.planned_drops`)."""

    # The card row the steps were worked out for; None on a frame with no row,
    # where nothing says how many cards or bottles a step would have.
    row: CardRow | None
    # How far the loop would drag the camera before its first drop were this
    # frame the battle's opening, down being positive; None where the village
    # will not measure, or the camera had already been dragged.
    drag: int | None
    steps: list[PlannedDrop]
    # The lattice the village's field model fitted on the frame, or why it
    # gave none, in which case a home village plan's steps are the plan's on
    # the reference camera (`plans.on_screen`) and a builder base plan's troops
    # its preset flank, as the loop plays them then.
    lattice: Lattice | None = None
    lattice_gap: LatticeGap | None = None
    # The troop line laid by tile, None where no lattice fitted, or no refused
    # ground read on the plan's stretch and the preset flank stands in.
    tiles: TileFlank | None = None


# How one round of the attack loop ended, which is the field a farming session
# actually decides on and was a sentence for the whole of this project's life.
#
# **Five of these are one battle that was fought, told apart by what came of
# it**, and the difference is where the next reader goes: `took_loot` is the
# ordinary win; `loot_unread` means nothing ever resolved the loot panel on a
# village that has one, so the round cannot be judged; `no_loot` means the army
# went down and came home empty, which is the tactic's problem; and
# `nothing_deployed` means not one card left the row, which is the loop's.
# Reporting the last two as one sentence sent readers to the wrong half more
# than once.
#
# **`deployed` is the builder base's own success and says less on purpose.**
# Nothing on that village reads loot at all — its elixir goes into a cart rather
# than the storages, and the box the home village's panel is read from is
# battlefield there — so what a night round can honestly claim is that troops
# went out. Sharing `took_loot` would put two meanings under one name on the two
# villages, which is the whole thing this replaced.
#
# The rest never reached a battle. `army_short` and `stock_full` are the two
# deliberate stand-downs, both before the search fee, and both end the whole
# series rather than the round: a storage does not empty itself while a run is
# going, and training is instant in the current game, so an army under the
# threshold is a composition that cannot reach it. `builder_free` and
# `lab_free` are two more, only on a run asked to watch for them: an idle
# builder or research slot is what the player wanted to hear about, and nothing
# a battle wins changes it. `no_opponent` is a
# matchmaker or a scout screen that never produced one, `all_skipped` is every
# candidate under the thresholds, and `stopped` is somebody asking for the run
# to end — including during the server wait. `no_attack_menu` is a screen the
# round could not open the menu on; `server_loading` is that screen outlasting
# the whole 45-minute wait and `server_flapping` is it loading and dropping
# back. `emulator_silent` is ADB not answering, and `other_village` is the game
# standing on the village this series does not play, which ends it: nothing here
# sails, and `ai_coc world --day` / `--night` is how the game gets moved. `session_taken` is
# another device logging in to the account, between rounds or mid-battle, which
# ends the series too: the player is on, and logging back in would log them out.
# `game_left` is the game no longer holding its display, on the way in, in the
# search or mid-battle (it crashed, or something else came to the front), which ends the series as well: every tap
# after it lands on another app, and the player may be the one who switched.
AttackOutcome = Literal[
    "took_loot",
    "deployed",
    "loot_unread",
    "no_loot",
    "nothing_deployed",
    "army_short",
    "stock_full",
    "builder_free",
    "lab_free",
    "no_opponent",
    "all_skipped",
    "stopped",
    "no_attack_menu",
    "server_loading",
    "server_flapping",
    "emulator_silent",
    "other_village",
    "session_taken",
    "game_left",
]
ThresholdWaiver = Literal["unreadable", "poor"]


class AttackReport(BaseModel):
    """What one run of the attack loop did, for the automation log."""

    # Which village it played, because the two are different games under one
    # command and a report that does not say is a report nobody can place. None
    # is a round that ended before it read either.
    world: World | None = "day"
    # How many times the army went down, **on the builder base**. More than one
    # is its second stage, which the game only offers after a first attack takes
    # the whole base, and 0 there is a round that never deployed.
    #
    # **The home village leaves it at 0 whatever happened**, which is worth
    # saying because the field reads as if it counted both: there `attacked`
    # answers the same question and answers it better, since it carries what the
    # opponent was advertising rather than only that there was one. So a caller
    # asking "did this round really fight" has to ask both ways, which is what
    # `commands.attack` does before it decides whether to rest between rounds.
    phases: int = 0
    skipped: int = 0
    # The opponent that was fought, as its scout screen advertised it — what was
    # **on offer**, not what came home. None means no battle was fought at all,
    # which is the one thing to test a round on. What actually landed is the
    # difference between two `read_stock` readings and nothing else: a full
    # storage takes none of what it is handed, and the star bonus pays on top.
    attacked: LootOffer | None = None
    outcome: AttackOutcome
    # Whether the scout countdown forced this battle rather than the loot
    # clearing the thresholds, which is only meaningful on a round that fought.
    # It is its own field rather than two more outcomes because it is orthogonal
    # to how the battle went: a forced opponent can take loot or deploy nothing
    # exactly as a chosen one can, and `can_skip` — the reading it comes from —
    # is not on the report.
    forced: bool = False
    # Why this battle went in without the loot thresholds, None where they
    # decided it: `unreadable` after `UNREADABLE_OPPONENTS` opponents in a row
    # whose loot would not read (the reader is broken, so `attacked` is all
    # zeros rather than a reading), `poor` after `POOR_SKIPS` in a row that
    # read under them (the thresholds may be too high for the league).
    waived: ThresholdWaiver | None = None
    # The stars the home village's result screen showed, None where the round
    # fought no battle, ended without the result screen, or the stars never
    # settled on it. The builder base reads none.
    stars: int | None = None
    # What the round read around it, so a series says what it brought home on
    # its own: the storages before its search (None where it never got that
    # far), the village's ceilings as the run read them, the builder base's
    # cart as the last trip to it found it, and the builder base battles since
    # that trip, whose elixir waits in the cart unread. Two rounds' storages
    # apart is what the rounds between them won.
    holding: VillageStock | None = None
    capacity: StorageCapacity | None = None
    cart: CartReport | None = None
    since_cart: int | None = None

    @computed_field
    @property
    def stock_full(self) -> bool:
        """Farming has met its goal, so the automation is meant to stop.

        **Derived rather than stored**, because it was the one thing the old
        sentence said that a field also said, and two places to look is how they
        drift. Kept under its own name because `takeover` owns where it leads and
        that skill reads it — and computed rather than plain
        so `result.json` carries it exactly as it did.
        """
        return self.outcome == "stock_full"


# The plates `attack --until-idle` can be told to watch. The shield plate
# counts nothing, so it is not one of them.
IdleRole = Literal["builder", "lab"]


class AttackOptions(BaseModel):
    """What one `attack` command was told to do, beyond the shared config file.

    Everything here is about the run rather than the tactic: how many rounds to
    play, when to stand down. The tactic itself lives in the config file and in
    whatever plan is handed in.
    """

    # What `--plan` said, played instead of the settings file's plan: a plan
    # file (a shipped name or a path), which names its own village, so a game on
    # the other one ends the series, or `ai` to ask Gemini each battle. None
    # plays the settings file's `plans` for the village the game is on.
    plan: str | None = None
    plan_out: Path | None = None
    minimums: LootOverrides = LootOverrides()
    # 0 keeps going until it is interrupted, which is what watching the loop play
    # needs: a tactic is judged over a run of battles rather than one.
    rounds: int = 1
    # Overrides `AppConfig.stop_at` for one run, with the `None` against `0`
    # split the loot overrides have: omitted keeps the file's percentage, zero never stands the run
    # down. Zero is what a test battle against a village the farming has just
    # filled needs — every storage is past the line, so the file's value would
    # end the series before it searched, and the code under test never runs.
    stop_at: int | None = None
    # Also stands the series down once one of these plates on this village
    # shows an idle slot, which is how a farming session waits on a builder or
    # the laboratory without a clock of its own. Empty watches neither.
    until_idle: list[IdleRole] = Field(default_factory=list)
    # Also stands the series down once its home village battles have won this
    # many stars between them, counting only the stars read; 0 watches none.
    # With `since`, the stars of the home village attack runs started since
    # then count too, so a series cut short is started again with the same
    # flags and plays only what is left.
    until_stars: int = 0
    since: datetime | None = None
    # External dataset folder to keep each battle's pre-drop frame and its
    # `worlds.tsv` entry, as given; None falls back to the settings file's
    # `battle_screens`. Independent of `--debug` and `frames/opening.png`.
    screens: Path | None = None


class AttackSeries(RootModel[list[AttackReport]]):
    """Every round one `attack` command ran, in the order they ran.

    A run told to keep going answers with all of them rather than only the last:
    what a session is judged on is how the rounds differ, and a single report
    cannot say whether the army was ready three times out of five.
    """

    root: list[AttackReport] = Field(default_factory=list)


# How a whole `attack` series ended, which its last round cannot say: a series
# stopped between rounds, one whose `--repeat` ran out and one interrupted all
# end on an ordinary round. `repeat_done` is the rounds asked for played out,
# `stopped` the state file asking it to stand down (`ai_coc stop`, or another
# command borrowing the emulator), `interrupted` a Ctrl-C, `stars_won` the
# stars `--until-stars` asked for read off the result screens. `emulator_silent`
# and `no_attack_menu` are rounds failing back to back (`ADAPTER_FAILURES`,
# `MENU_FAILURES`), and the rest are the round outcomes that end a series on
# their own.
SeriesEnding = Literal[
    "repeat_done",
    "stopped",
    "interrupted",
    "stars_won",
    "stock_full",
    "builder_free",
    "lab_free",
    "army_short",
    "other_village",
    "session_taken",
    "game_left",
    "emulator_silent",
    "no_attack_menu",
]


class ScreensSummary(BaseModel):
    """Pre-drop battle screens kept in an external dataset folder during one `attack` run."""

    folder: Path
    day: int = 0
    night: int = 0
    unwritten: int = 0

    @property
    def saved(self) -> int:
        return self.day + self.night


class AttackRun(BaseModel):
    """What one `attack` command answers: how the series ended, and every round it played."""

    ending: SeriesEnding
    rounds: AttackSeries = Field(default_factory=AttackSeries)
    screens: ScreensSummary | None = None


class ScoutOptions(BaseModel):
    """What one `dataset scout` command was told: where its frames go, how many, and the gold it keeps.

    `keep_gold` is the gold no search may take the village under; 0 keeps none.
    """

    folder: Path
    count: int = 100
    keep_gold: int = 0


# How a `dataset scout` run ended. `collected` is the frames asked for kept,
# `gold_floor` the next search's fee about to take the gold under `keep_gold`,
# `gold_unread` a run with a floor whose gold is not known (never read, or not
# read before any fee was seen), `stopped` the state
# file asking it to stand down (`ai_coc stop`, or another command borrowing the
# emulator), `unwritable` the folder refusing `WRITE_FAILURES` frames in a row,
# `unreadable` the loot reader failing `UNREADABLE_OPPONENTS` opponents in a
# row, `no_opponent` `SEARCH_MISSES` searches in a row finding nobody, `on_night`
# the game on the builder base, and the rest as an attack round names them.
ScoutOutcome = Literal[
    "collected",
    "gold_floor",
    "gold_unread",
    "stopped",
    "unwritable",
    "unreadable",
    "no_opponent",
    "on_night",
    "session_taken",
    "game_left",
    "server_loading",
    "server_flapping",
    "no_attack_menu",
    "emulator_silent",
]


class ScoutReport(BaseModel):
    """What one `dataset scout` command answers: the frames it kept, where, and the gold its searches took.

    `gold_before` is the gold on the village before the first search and
    `gold_after` the last reading, either None where the gold was not known.
    `forced` is the battles a scout countdown started, waited out with
    nothing deployed; `unwritten` the frames that would not write.
    `stranded` says the run left a search and no village came back, so the
    game may still be on a scout screen whose countdown ends in a battle.
    """

    outcome: ScoutOutcome
    folder: Path
    saved: int = 0
    gold_before: int | None = None
    gold_after: int | None = None
    forced: int = 0
    unwritten: int = 0
    stranded: bool = False


class FarmedVillage(BaseModel):
    """What one attack series brought home on the village it played.

    `gained` is the last storage reading less the first, None where the
    storages never read. They are read before each round, so `uncounted` is
    the battles fought before the first reading or after the last, whose loot
    is in no difference. `held` and `capacity` are the last reading.
    `cart_now` is what the builder base's cart held after the last trip to it
    (0 after one that emptied it) and `cart_gained` what it held more than
    after the first, each None where a trip could not say, and `cart_capacity`
    its ceiling where a trip read one; `cart_unread` is the battles since the
    last trip, whose elixir is in the cart and in neither reading.
    `waived_unread` and `waived_poor` are the battles fought without the loot
    thresholds, by `AttackReport.waived`. `stars` is what the home village's
    battles won between them as their result screens showed it, and
    `stars_unread` the battles whose stars did not read. `ending` is
    how the series ended, None for one still going, killed, or recorded before
    series named their endings with a last round that does not say.
    """

    world: World
    battles: int
    gained: VillageStock | None = None
    uncounted: int = 0
    held: VillageStock | None = None
    capacity: StorageCapacity | None = None
    cart_gained: int | None = None
    cart_now: int | None = None
    cart_capacity: int | None = None
    cart_unread: int = 0
    waived_unread: int = 0
    waived_poor: int = 0
    stars: int = 0
    stars_unread: int = 0
    ending: SeriesEnding | None = None


class Patch(BaseModel):
    """One connected patch of one colour, grown a row at a time by `parsers.regions`.

    Mutable, because that is what growing means: `absorb` folds a patch on the
    row above into this one, and a frozen model would have to rebuild both.

    **It was a `__slots__` class in `parsers.home`, and its own docstring gave
    the reason: "it lives for the length of one scan and never leaves this
    module".** The second half had stopped being true — `parsers.clan`
    annotated with it and `parsers.building` scanned with it — which is what
    made it the one structured value here crossing a module boundary without
    being a model.

    The other half of that reasoning was speed, and it does not survive being
    measured either. Swept over the committed fixtures the worst frame builds
    3644 of these; the whole scan on that frame costs 5.1 ms as a slotted class
    and 11.0 ms as a model, inside a `collect_bubbles` that costs 54 ms and
    behind a capture that costs 700. The 5.8 ms bought a rule with one
    unexplained exception in it.
    """

    left: int
    right: int
    top: int
    bottom: int
    count: int

    @classmethod
    def row(cls, left: int, right: int, row: int) -> Patch:
        """A patch that is so far one horizontal run on one row.

        Pydantic takes keywords only, where the slotted class this replaced was
        built positionally from three of its five fields and derived the other
        two. This is where that derivation went.
        """
        return cls(left=left, right=right, top=row, bottom=row, count=right - left + 1)

    def absorb(self, other: Patch) -> None:
        self.left = min(self.left, other.left)
        self.right = max(self.right, other.right)
        self.top = min(self.top, other.top)
        self.bottom = max(self.bottom, other.bottom)
        self.count += other.count

    @property
    def middle(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    def sized(self, width: tuple[int, int], height: tuple[int, int], fill: float) -> bool:
        across, down = self.right - self.left + 1, self.bottom - self.top + 1
        return (
            width[0] <= across <= width[1]
            and height[0] <= down <= height[1]
            and self.count / (across * down) >= fill
        )


class ResourceBubble(BaseModel):
    """A collector marker on the home village, and what it is holding.

    Tapping one collects it outright: no menu opens and nothing asks. So the
    marker is both the target and the receipt, since a collected one disappears.
    """

    model_config = ConfigDict(frozen=True)

    resource: Literal["gold", "elixir", "dark"]
    point: tuple[int, int]


# How one `collect` run ended on the **home village**. The builder base has no
# collectors at all and one cart instead, which is why `cart` is its own answer
# rather than more values here: what happened there is `CartReport`'s to
# say, and duplicating its outcomes would be the same answer in two
# vocabularies.
CollectOutcome = Literal[
    "collected", "nothing_to_collect", "no_village", "on_night", "stock_unread", "cart"
]


class CollectReport(BaseModel):
    """What one sweep of the collectors picked up.

    The amounts are what the storages actually gained rather than what the
    markers promised, because a storage already full takes none of it and a
    marker tapped twice pays once. `markers` is how many markers stood when
    their kind was tapped, one tap emptying every collector of a kind, so the
    two disagreeing is the interesting case rather than an inconsistency.

    **The two villages do different jobs under one command**, so the builder
    base's trip comes back whole in `cart` rather than squeezed into fields
    named for collector markers — which is what it used to be, with `markers=1`
    standing in for "the cart paid something".
    """

    markers: int = 0
    gold: int = 0
    elixir: int = 0
    dark: int = 0
    outcome: CollectOutcome
    cart: CartReport | None = None


# How a trip to the builder base's 聖水車 ended. `collected` and `empty` are both
# a cart that was opened and pressed, told apart by whether the storage moved;
# the three `locked*` are a cart that was opened and whose 收集 the game had
# greyed, which is the one the loop used to report as an empty cart.
#
# **The greyed button is split by the `held / capacity` line beside it**
# (`loot_cart_load`): `locked_holding` is loot banked behind a full 聖水 storage,
# `locked_empty` a cart with nothing in it, and `locked` a greyed button whose
# line would not read, which says what the button looks like and not why.
#
# The rest are failures: `not_parked` never went looking, `not_night` was not
# on the builder base at all, `not_found` tapped every candidate spot without
# opening anything, and `unreadable` collected against a storage bar that would
# not resolve on one side or the other.
CartOutcome = Literal[
    "collected",
    "empty",
    "locked",
    "locked_holding",
    "locked_empty",
    "not_found",
    "not_parked",
    "not_night",
    "unreadable",
]


class CartReport(BaseModel):
    """What one trip to the builder base's loot cart did.

    **Named answers because the old two were wrong about five of them.** This
    used to be an `int | None`, where None meant the camera never parked and 0
    meant everything else — an empty cart, a cart nobody found, a village that
    was not the builder base, a cart whose sheet would not read, and a cart
    behind a button the game had locked. Measured live, that last one is the
    ordinary state of a village that has been farmed: both storages at capacity,
    135 843 elixir of a 1 600 000 cart, and a report saying 推車裡沒有東西可以收.
    **The cart was 8% full rather than standing full**, which is worth being
    exact about.

    **`locked` then said what the button looked like and not why**, and the two
    reasons behind it want opposite things done: a cart the loop emptied minutes
    ago is nothing to act on, and one holding loot behind a full 聖水 storage is
    a village banking elixir in its cart, which stops earning only once the cart
    is full too. The sheet
    writes the amount beside the button, so `locked_holding` and `locked_empty`
    are read rather than inferred, and `locked` is kept for the button grey with
    that line unread. **`locked_empty` is the game greying the button over an
    empty cart**, which it does whatever the storages hold: measured on the
    committed frame, 0 / 1 600 000 with the builder base's elixir at 3%.

    `elixir` is what the storage really gained rather than what the cart
    promised, for the reason `collect` judges its markers that way: a full
    storage takes none of what it is handed. `held` is the other number — what
    the cart says is in it — and `capacity` the one after the slash, the most it
    will hold. Those two come as a pair, and only ever on a trip that collected
    nothing.
    """

    model_config = ConfigDict(frozen=True)

    outcome: CartOutcome
    elixir: int = 0
    held: int | None = None
    capacity: int | None = None

    @field_validator("outcome", mode="before")
    @classmethod
    def _renamed(cls, value: object) -> object:
        """A journal line from before the villages were day and night calls `not_night` `wrong_world`."""
        return "not_night" if value == "wrong_world" else value


class ShieldState(BaseModel):
    """Whether a shield is up over the home village, and for how much longer.

    **The bar has a state that carries no countdown at all**, which is why a
    countdown alone would not do: with no shield the game writes 無 there beside
    a green +, and a reader that only looked for digits would report that
    exactly as it reports a frame it could not make out. Those are opposite
    instructions — one says the village is being farmed by other people right
    now, the other says to look again.

    **So `up` is derived from `remaining` rather than stored beside it.** 無
    carries no countdown to read, and a shield that is up but whose countdown
    will not resolve is reported as no `ShieldState` at all rather than as one
    with an empty countdown, because it cannot be told apart from the bar being
    covered. Two stored fields let that combination be
    written down anyway: `shield_state` never returned it, `_shield_line` had a
    branch testing for it that nothing could reach, and that dead branch was the
    only thing in the code suggesting the two were distinguishable.

    The bar being absent altogether is not a state here — the builder base has
    no shield bar, so its callers get no `ShieldState` rather than one saying
    False. **Which of those two a None is comes off the world**: on the builder
    base it is structural, and on the home village it is a bar this frame could
    not read, which nothing follows up: the shield is not watched
    (.agents/skills/dev-rules/references/upkeep.md).
    """

    model_config = ConfigDict(frozen=True)

    remaining: int | None = None

    @computed_field
    @property
    def up(self) -> bool:
        """Whether a shield is up at all, which is exactly a countdown having read.

        **Computed rather than stored**, on `RoundReport.stock_full`'s reasoning:
        the name is what a reader of `result.json` looks for, so it stays in
        the file, while the state the docstring
        above rules out stops being expressible at all.

        The model is what carries the third answer, not this: a caller with no
        `ShieldState` has either a builder base, which structurally has no
        plate, or a reading to take again. Collapsing this to a bare
        `int | None` would lose that, which is the cleanup to refuse.
        """
        return self.remaining is not None


class StockReport(BaseModel):
    """What the village on screen is holding, against what its storages take when full.

    **The question nothing could answer without starting a run.** The storages
    are read on the way past by every loop that farms or spends, and the numbers
    reached a caller only as a line in that run's log — so a session that wanted
    to know where a village stood had to start something that drives the game
    for minutes, or capture a frame and read it by hand at whatever camera
    happened to be up. Both are how a session ends up telling somebody a village
    is full when its loot was spent an hour ago.

    Read-only and about the village that is on screen: `world` says which one
    that turned out to be rather than promising either, because crossing is
    `ai_coc world`'s job and a status check that sails a boat is no longer one.

    `filled` carries the share of each ceiling that has been read, which is the
    form every decision here is actually made in — `stop_at` is a percentage,
    and a caller working it out from two numbers is a caller that can get it
    wrong.

    **The first report here with no `message`, and the argument it made is now
    the house rule.** This reports three numbers, and every state it can be in
    is already readable off the fields: no `world` is a screen that is not a
    village, a `world` with no `held` is a village whose bars this frame could
    not resolve, and a name missing from `filled` is a ceiling that would not
    read. A sentence saying any of that again is the same answer twice, which is
    what it was doing. Where a report's fields really cannot say which branch a
    run came back from it carries a named outcome instead of prose: a wording
    nobody can match on is what makes a sentence worse than a field rather
    than merely redundant. No report here carries a `message` any more, and the
    Chinese a person reads is built from the outcome at the edge, in
    `commands.py`.
    """

    world: World | None = None
    held: VillageStock | None = None
    capacity: StorageCapacity = StorageCapacity()
    # Written with its sign, because the one thing a reader does with this is
    # read it. A resource whose ceiling would not read is absent rather than
    # zero: nothing is known about how full it is, and a 0 there reads as empty.
    filled: dict[str, str] = Field(default_factory=dict)
    # The account's gems off the same frame, the one number the skills guard
    # real money with; None where they did not read.
    gems: int | None = None


# How one counter came back, read off the village frame without opening
# anything: its digits, digits that would not resolve, or no village to read.
PlateCountOutcome = Literal["counted", "unread", "not_a_village"]


class PlateCount(BaseModel):
    """What one counter's own digits say: how many slots are idle, out of how many.

    The village on screen only, since the counters are drawn on the village they
    count; the timers on `StatusReport` cover both.
    """

    world: World | None = None
    role: PlateRole = "builder"
    free: int | None = None
    total: int | None = None
    outcome: PlateCountOutcome


# Who an upgrade is waiting on: a builder, a research slot, or the pet house.
UpgradeRole = Literal["builder", "lab", "pet"]


class UpgradeTimer(BaseModel):
    """One upgrade still running, and when it really finishes.

    `timer` is what the export says, which is seconds at normal speed — the
    same number the panel draws, and the one a potion leaves alone while it
    makes the clock run faster. `seconds` is that worked through the speed-up
    the export says is running, from the export's own moment, and `done_at` is
    the same instant on the clock. `role` is None for a section nobody has seen
    carry a timer yet, which is reported unboosted rather than dropped.
    `max_lvl`, `limited_lvl` and `next` are the merged row's (`ExportRow`), so
    whether the same thing can be upgraded again once this finishes is read
    here rather than off the export; `next` is the level after the one being
    bought. `helper` is the data_id of the helper working on it, counted in
    `seconds`, and `helper_until` the instant its work there ends; a row an
    export saved before helper rows carried their `multiplier` has the second
    without the first, and its helper is not counted. `recurrent` is a job its
    slot's helper was sent to with 將被指派直到升級完成 ticked, which it goes
    back to after each cooldown until this level is done.
    """

    model_config = ConfigDict(frozen=True)

    world: World
    role: UpgradeRole | None
    # The export's section, without the builder base's trailing `2`; a journal
    # line written before the merge still carries it.
    section: str
    data_id: int
    zh: str | None = None
    # A journal line written before the merge has the community table's
    # English name, under `name`.
    en: str | None = Field(default=None, validation_alias=AliasChoices("en", "name"))
    level: int | None = None
    max_lvl: int | None = None
    limited_lvl: int | None = None
    next: NextUpgrade | None = None
    timer: int
    # On the job an event's goblin builder or researcher is doing.
    extra: bool = False
    boost: str | None = None
    helper: int | None = None
    helper_until: str | None = None
    recurrent: bool = False
    seconds: int
    done_at: str


class ClockTower(BaseModel):
    """When the builder base's clock tower can be started again.

    `ready_in` 0 is a tower that can be started now. `boosting` is the seconds
    left on one running, which the cooldown counts through rather than after.
    """

    model_config = ConfigDict(frozen=True)

    ready_in: int
    ready_at: str
    boosting: int | None = None


class HelperCooldown(BaseModel):
    """When one helper of the Helper Hut can be sent again; `ready_in` 0 is now.

    `multiplier` is the extra work per second its level adds to the slot it
    speeds, and `recurring` the running job of that slot it was sent to with
    將被指派直到升級完成 ticked, which it goes back to after its cooldown.
    """

    model_config = ConfigDict(frozen=True)

    data_id: int
    zh: str | None = None
    en: str | None = None
    level: int | None = None
    ready_in: int
    ready_at: str
    multiplier: int | None = None
    recurring: str | None = None


class GoblinSlots(BaseModel):
    """A home village counter holding more slots than its buildings give, which is an event's goblin.

    `total` is the counter's, `regular` the export's huts or laboratory, and
    `idle` the goblin slots with no job marked `extra`.
    """

    model_config = ConfigDict(frozen=True)

    role: PlateRole
    regular: int
    total: int
    idle: int


class PaidShare(BaseModel):
    """What one purchase on a village paid against the tables' list price or list time for that level.

    `status` scales the next levels' list prices and times by it, since an
    event discounts every upgrade of a village alike (2026-11-12: all 24 home
    village purchases paid 0.4 of list, the builder base's one 0.8). `at` and
    `item` say which purchase it was, so the estimate names its source.
    """

    model_config = ConfigDict(frozen=True)

    share: float
    at: datetime
    item: str


class Notes(BaseModel):
    """The user's standing instructions for each village, one per item, kept by `ai_coc note`.

    Things he asked for that outlive any one watch, such as what to upgrade once
    a running upgrade finishes; an item is dropped once it is done.
    """

    model_config = ConfigDict(frozen=True)

    day: list[str] = Field(default_factory=list)
    night: list[str] = Field(default_factory=list)

    @property
    def revision(self) -> str:
        """Four hex digits of both lists, which `note add` and `note done` must be handed back.

        Worked out of the lists rather than stored, so a loop running a build
        from before it, which writes back only the lists, cannot leave it stale.
        """
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()[:4]


class StatusReport(BaseModel):
    """Where both villages' upgrades stand, and what the village on screen holds.

    **The timers come out of the game's own export, for both villages at once.**
    The panels used to be read instead, one village at a time with a model
    naming each row, and they draw the countdown at normal speed whatever is
    running — a builder potion left a job reading six hours that finished in
    forty minutes. The export carries every running upgrade and every speed-up,
    so `timers` is that worked through, soonest first, and nothing sails.

    What the export does not carry comes off the village on screen: the plates'
    idle counts, the storages, the shield and the day's stars. `export` says whether the timers
    were read at all, since an empty list is also a village with nothing
    running. `status --last` reads the newest saved export and nothing on
    screen, so its `builder`, `lab` and `stock` are None and its `export`
    `read_back`.
    """

    world: World | None = None
    builder: PlateCount | None = None
    lab: PlateCount | None = None
    stock: StockReport | None = None
    # None on the builder base, which has no shield plate at all rather than one
    # saying there is no shield.
    shield: ShieldState | None = None
    # How many of the home village's five daily bonus stars are won; None where
    # the row did not read, and on the builder base, which has none.
    daily_stars: int | None = None
    # When they reset next, as an `attack` last read it off the attack menu; None
    # where the journal has no reset still ahead.
    stars_reset_at: datetime | None = None
    export: ExportOutcome
    exported_at: str | None = None
    boosts: Boosts = Field(default_factory=Boosts)
    timers: list[UpgradeTimer] = Field(default_factory=list)
    # None where the export has no clock tower, or one being upgraded.
    clock_tower: ClockTower | None = None
    helpers: list[HelperCooldown] = Field(default_factory=list)
    # The home village's builders and research slots without an event's
    # goblins, off the export; `goblins` the counters read past them, only
    # where the home village's counters were read.
    regular: dict[PlateRole, int] = Field(default_factory=dict)
    goblins: list[GoblinSlots] = Field(default_factory=list)
    # The newest purchase per village within `DISCOUNT_FRESH` whose price
    # resolves against the tables, and the newest whose charged time does; a
    # village with none has its next levels at list price and list time.
    paid: dict[World, PaidShare] = Field(default_factory=dict)
    timed: dict[World, PaidShare] = Field(default_factory=dict)
    # The state file's, so whoever reads the report reads the user's
    # instructions with it; never applied to a row.
    notes: Notes = Field(default_factory=Notes)

    @computed_field
    @property
    def notes_revision(self) -> str:
        """`notes.revision`, which `note add` and `note done` take, in the JSON as in the text."""
        return self.notes.revision


# How one `view` command left the camera. `parked` is the whole job done;
# `not_a_village` is a screen no gesture may be aimed at, since a finger lands on
# whatever is drawn under it, and is answered with `times` 0 when it was found
# before the pinch rather than after; `zoomed_in` is `--zoom in`, where
# the park would undo the request and could not settle anyway; and
# `never_settled` is a park that failed, a camera that would not stop moving or
# a pinch the game kept reading as a drag (#667), which leaves every remembered
# coordinate off; and `selected` is a
# village with a building or a wall left selected, whose button row the park's
# drag would start on instead of moving the camera (#429).
ViewOutcome = Literal["parked", "not_a_village", "zoomed_in", "never_settled", "selected"]


class ViewReport(BaseModel):
    """What one `view` command asked of the camera, and what it settled.

    There is nothing to read back for the scale. The game exposes no zoom level
    and it is not written anywhere on screen, so `zoom` and `times` say what was
    sent rather than what the camera ended up at — and a zoom the camera was
    already at is a no-op rather than an error. The **position** is different:
    the park answers whether it arrived, and `outcome` is that answer.

    **This model was one `message` and nothing else**, which is why it gained
    four fields rather than losing one: everything it said was in the sentence.
    """

    model_config = ConfigDict(frozen=True)

    zoom: Literal["in", "out"] = "out"
    times: int = 0
    world: World | None = None
    outcome: ViewOutcome


PressOutcome = Literal[
    "pressed", "sheet_up", "dialog_up", "on_hud", "menu_gems", "green_button", "in_battle"
]


class PressReport(BaseModel):
    """What one `tap` or `swipe` did, and the frame it left behind.

    The frame is the answer as much as the outcome is: the agent driving these
    reads the screen off it to decide the next press. A refused press keeps the
    frame it was refused on, which is the screen still standing.
    """

    model_config = ConfigDict(frozen=True)

    gesture: Literal["tap", "swipe"]
    points: list[tuple[int, int]]
    outcome: PressOutcome
    frame: Path


BoostOutcome = Literal[
    "boosted",
    "not_night",
    "selected",
    "never_settled",
    "not_ready",
    "no_free_boost",
    "not_taken",
    "unexpected",
]


class BoostReport(BaseModel):
    """What one `boost` found on the builder base, and the frame it left behind.

    `marker` is where the clock tower's ready marker was read and `button` where
    the free boost was, each None when the run stopped before finding it.
    """

    model_config = ConfigDict(frozen=True)

    marker: tuple[int, int] | None = None
    button: tuple[int, int] | None = None
    outcome: BoostOutcome
    frame: Path


# The Helper Hut's helpers `helper` drives: the Builder's Apprentice, which
# speeds the builders' jobs, and the Lab Assistant, the laboratory's. The hut
# has two more, the Alchemist and the Prospector, which convert resources
# rather than speed a job: the Prospector has its own command, `prospector`.
HelperName = Literal["apprentice", "assistant"]
# The hut's pages `helper` and `prospector` open, one per helper they drive.
HutPage = Literal["apprentice", "assistant", "prospector"]
# What `helper` does with one: `send` it to a running job, `cancel` the
# recurring dispatch (將被指派直到升級完成) it is on.
HelperAction = Literal["send", "cancel"]

# How one `helper` run ended. `sent`, `sent_elsewhere`, `cancelled` and
# `unconfirmed` pressed the dialog's 確認, and the export read afterwards shows
# what it was for, the helper on another job, or neither; every other one
# pressed nothing that sends or stops a helper.
HelperOutcome = Literal[
    "sent",
    "sent_elsewhere",
    "cancelled",
    "unconfirmed",
    "on_night",
    "no_village",
    "no_export",
    "no_helper",
    "cooling",
    "not_running",
    "ambiguous",
    "no_recurring",
    "no_hut",
    "rows_disagree",
    "no_dialog",
    "box_stuck",
]


class HelperReport(BaseModel):
    """What one `helper` run did with one helper, and the frames it left.

    `item` is the job: the name `send` was given, or the job whose recurring
    dispatch `cancel` found. `recurring` is what `send` was asked to leave
    將被指派直到升級完成 at. `ready_at` is when the export read first says the
    helper can be sent, `running` the slot's running jobs as the hut lists
    them, longest left first. `helping` and `recurrent` come off the export
    read after the press: the job the helper works on now, and whether a
    recurring dispatch stands for it after this run (on `send`, the job it
    went to carries one; on `cancel`, any job of its slot still does). `dialog`
    is the dialog as it stood right before its 確認, `frame` the screen after
    that press, or the one a run that pressed nothing stopped on.
    """

    model_config = ConfigDict(frozen=True)

    action: HelperAction
    helper: HelperName
    item: str | None = None
    recurring: bool = False
    outcome: HelperOutcome
    ready_at: str | None = None
    running: list[str] = Field(default_factory=list)
    helping: str | None = None
    recurrent: bool | None = None
    dialog: Path | None = None
    frame: Path | None = None


# The hero equipment ores, top to bottom on the Prospector's reels and the
# equipment tab's bars: Shiny, Glowy and Starry Ore.
Ore = Literal["shiny", "glowy", "starry"]


class OreStock(BaseModel):
    """One number per ore: what the equipment tab's bars hold, or what their tooltips say they hold when full."""

    model_config = ConfigDict(frozen=True)

    shiny: int
    glowy: int
    starry: int


# How one `prospector` run ended. `converted` and `unconfirmed` pressed the
# confirmation's 確認, and the export read afterwards carries the Prospector's
# cooldown or does not; `read` was asked to convert nothing and read the ores;
# every other one pressed nothing that converts (`no_prompt` pressed 轉換,
# which only raises the confirmation).
ProspectorOutcome = Literal[
    "converted",
    "unconfirmed",
    "read",
    "on_night",
    "no_village",
    "no_export",
    "no_prospector",
    "cooling",
    "no_tab",
    "no_ceilings",
    "no_plate",
    "no_window",
    "reels_stuck",
    "not_offered",
    "no_prompt",
]


class ProspectorReport(BaseModel):
    """What one `prospector` run read and converted, and the frames it left.

    `give` and `take` are the ores it was asked to convert from and into, both
    None on a run asked only to read. `ready_at` is when the export read first
    says the Prospector is free, `held` and `ceilings` the ores on the
    equipment tab before any press and what each holds when full, `after` the
    ores once the window has shut, and `ready_after` the cooldown's end on the
    export read after the press. `dialog` is the confirmation 轉換 raised as
    it stood right before its 確認, `frame` the screen after that press, or
    the one a run that pressed nothing stopped on.
    """

    model_config = ConfigDict(frozen=True)

    give: Ore | None = None
    take: Ore | None = None
    outcome: ProspectorOutcome
    ready_at: str | None = None
    held: OreStock | None = None
    ceilings: OreStock | None = None
    after: OreStock | None = None
    ready_after: str | None = None
    dialog: Path | None = None
    frame: Path | None = None


RunnerStatus = Literal["running", "stopping", "idle"]


class Caller(BaseModel):
    """Who asked for a run, in the caller's own words from the command line.

    Several agents and the user drive the one emulator, and the state file used
    to say only which command held it. The day an agent took a running emulator
    for a leftover and killed it, finding out which session had done that meant
    digging through that agent's own conversation database. Nothing checks these
    three: they are whatever the caller passed, and blank when it passed none.
    """

    model_config = ConfigDict(frozen=True)

    agent: str = ""
    session: str = ""
    mission: str = ""


LoanEnd = Literal["returned", "cancelled"]


class Loan(BaseModel):
    """The emulator taken from one agent's run by another, to be handed back.

    Agents in different runtimes cannot message each other, so the lender learns
    it was borrowed from, and when to start its run again, from this record
    alone. `until` is None while the borrower is driving, and otherwise when an
    idle loan lapses. Every field has a default, because a loan that fails to
    validate would fail the whole record with it.
    """

    model_config = ConfigDict(frozen=True)

    lender: Caller = Field(default_factory=Caller)
    borrower: Caller = Field(default_factory=Caller)
    since: datetime | None = None
    until: datetime | None = None
    ended: LoanEnd | None = None


class Hold(BaseModel):
    """One session's hold on the emulator across its commands.

    The lock is per command, so the gap between two commands of one session
    read as a free emulator: on 2026-11-12 a test's `status` claimed between a
    takeover's `view` and its `tap`, and the `tap` then pressed a point read
    off a frame older than the test. `since` is when this session took it and
    is kept across its renewals; `until` is None while the holder's own command
    drives, and otherwise when the hold lapses. Every field has a default, as
    on `Loan`, so a hold that fails to validate cannot fail the record.
    """

    model_config = ConfigDict(frozen=True)

    holder: Caller = Field(default_factory=Caller)
    since: datetime | None = None
    until: datetime | None = None
    ended: LoanEnd | None = None


class HoldReport(BaseModel):
    """What `ai_coc hold` left: whose hold, since and until when, and who drove before it.

    `last` and `last_command` are the record this claim replaced, so the agent
    knows whose screen it starts on: its own last command, or somebody else's.
    """

    model_config = ConfigDict(frozen=True)

    holder: Caller
    since: datetime | None
    until: datetime
    last: Caller | None = None
    last_command: str = ""


class Watch(BaseModel):
    """The `ai_coc watch` process an agent sleeps on until an upgrade comes due.

    It drives nothing, so it has a section of the state file to itself rather
    than the emulator's lock. It used to be a record with no process behind it,
    and an agent wrote one with nothing scheduled to wake it: every other agent
    then took the timers for watched, and nobody woke (2026-10-12). Now the
    record is the sleeping process, so whether anyone is watching is whether its
    pid is alive, read the same way as the emulator's holder. Its fields mean
    what the emulator record's do; `next_at` is when it wakes.
    """

    model_config = ConfigDict(frozen=True)

    status: RunnerStatus = "idle"
    pid: int = 0
    pid_created: float | None = None
    started: datetime | None = None
    ended: datetime | None = None
    log: Path | None = None
    caller: Caller = Field(default_factory=Caller)
    stop_by: Caller | None = None
    next_at: datetime | None = None
    about: str = ""
    # Whether the session sleeping here farms between wakes (`watch --farms`),
    # which another session reads before sending a farm loop of its own.
    farms: bool = False


# `nothing_due` is a watch asked to wake on the saved export's upgrades with
# none running and nothing else to wait for: it never slept.
WatchOutcome = Literal["due", "stopped", "nothing_due"]
# What `ai_coc stop` reaches: both sections of the state file, or one of them.
StopTarget = Literal["all", "emulator", "watch"]


class WatchReport(BaseModel):
    """How one `ai_coc watch` ended: it reached `next_at`, somebody stopped it, or it had nothing to wait for.

    `stop_by` is the stopper's own `--mission` as well as its name, and it is
    carried here because the state file's watch section is overwritten the
    moment a newcomer takes it over: the agent this wakes reads why from this.
    """

    model_config = ConfigDict(frozen=True)

    caller: Caller
    next_at: datetime | None
    about: str
    ended: datetime
    stop_by: Caller | None = None
    outcome: WatchOutcome
    # Until when `watch --hold` left this session's hold after waking; None
    # without `--hold`, or when the hold no longer stood by then.
    held_until: datetime | None = None


# What `ai_coc stop` did to each section: asked a run or a watch to stand down,
# or found nothing; and, beside the emulator's, what became of a loan or a hold
# standing on it. A borrower's or holder's command still running keeps its loan
# or hold; one nobody is driving on is cancelled.
EmulatorStop = Literal["asked", "nothing_running"]
LoanStop = Literal["kept", "cancelled"]
HoldStop = Literal["kept", "cancelled"]
WatchStop = Literal["asked", "nothing_watching"]


class StopReport(BaseModel):
    """What `ai_coc stop` changed in the state file.

    A section `target` left alone is None. `command` and `pid` are the run
    asked to stand down; `loan` is None where no loan stood, and `lender` whose
    run it was lent from; `hold` is None where no hold stood, and `holder` the
    session it was; `watcher` is the watch asked.
    """

    target: StopTarget
    emulator: EmulatorStop | None = None
    command: str = ""
    pid: int | None = None
    loan: LoanStop | None = None
    lender: Caller | None = None
    hold: HoldStop | None = None
    holder: Caller | None = None
    watch: WatchStop | None = None
    watcher: Caller | None = None


# `returned` handed a loan back, and the caller's hold with it; `released`
# ended the caller's hold with nothing lent; `no_loan` found nothing of the
# caller's standing; `not_yours` found another session's hold and changed nothing.
GivebackOutcome = Literal["returned", "released", "no_loan", "not_yours"]


class GivebackReport(BaseModel):
    """What `ai_coc giveback` handed back: a loan, and whose run it goes back to, or a hold, and whose."""

    outcome: GivebackOutcome
    lender: Caller | None = None
    holder: Caller | None = None


# Why a command stood down before doing anything: the loan its `--yield` claim
# queued behind was cancelled by `ai_coc stop`, another device logged in to
# the account, `watch` or `note` found no state file to write into, another
# session holds the emulator between its commands, this session's own hold no
# longer stands under a `tap`, `swipe`, `confirm` or `watch --hold`, the hold
# it queued behind was cancelled by `ai_coc stop`, `watch --upgrades` found
# the newest saved export taken before the newest confirmed press, or a survey's
# battle (`probe`, `bounds`) lost the game from the screen.
StandDownOutcome = Literal[
    "loan_cancelled",
    "session_taken",
    "no_state_file",
    "held",
    "no_hold",
    "hold_cancelled",
    "stale_export",
    "game_left",
]


class StandDownReport(BaseModel):
    """A command that stood down, written as its answer so it never reads as a killed process.

    For the three about a hold, `holder` is whose hold it was (for `no_hold`,
    whoever holds now or drove last, so the agent sees whether that was
    somebody else), `command` that session's command, and `until` when its
    hold lapses, None while that command drives. For `stale_export`,
    `exported_at` is when the game took the export and `confirm_run` the run
    of the confirm it predates.
    """

    outcome: StandDownOutcome
    holder: Caller | None = None
    command: str = ""
    until: datetime | None = None
    exported_at: str | None = None
    confirm_run: str = ""


# Where one run stands, read off the journal and its process: its `end` line
# written (or, its process gone, its `result.json` with the line lost),
# driving, waiting for the emulator, or gone with neither, which is a run
# killed or crashed. `no_such_run` is no `start` line for that name.
WaitOutcome = Literal["finished", "running", "queued", "gone", "no_such_run"]


class WaitReport(BaseModel):
    """Where one run stands, as `ai_coc wait` found it.

    `quiet` is how long its `run.log` has gone unwritten, in seconds. `holder`
    is, while it queues, the run directory of the live run holding the
    emulator, None when only a loan nobody is driving on stands in its way.
    `exit` and `run_outcome` are off its `end` line, the outcome being what the
    run reported (an attack's ending).
    """

    log: Path
    outcome: WaitOutcome
    command: str = ""
    pid: int | None = None
    quiet: int | None = None
    holder: Path | None = None
    exit: int | None = None
    run_outcome: str | None = None


class RunnerState(BaseModel):
    """Who is driving the emulator, kept between runs rather than during one.

    There is one emulator, so two commands at once interleave taps on the same
    display. Nothing wrote that down before this: a session that wanted the
    screen had to be told in the chat whether a farming run was up, and a run
    killed outright left the same trace as one that never started.

    **`idle` is the answer to a different question than a missing file.** A run
    that has finished leaves this behind holding what it was and where its log
    went, which is what a session asking "can I have the screen" is really
    asking. Deleting the file by hand is the escape hatch for whoever no longer
    has an agent to ask nicely with, and reads as a stop for that reason.

    `pid` is what separates a run still going from one that was killed, and what
    keeps a release from writing over a claim that is not its own. `pid_created`
    is when that process started, which is what tells the holder from a later
    process that happened to be handed the same pid: `commands.claim` treats the
    file as a lock and waits out a live holder, so a stale record must not read
    as one.
    """

    model_config = ConfigDict(frozen=True)

    status: RunnerStatus = "idle"
    pid: int = 0
    command: str = ""
    started: datetime | None = None
    ended: datetime | None = None
    # Where this run's own log went, so a reader is one step from the whole of
    # it. The alternative was copying the progress in here and keeping two
    # records of one run in step, which is the arrangement that goes stale.
    log: Path | None = None
    caller: Caller = Field(default_factory=Caller)
    pid_created: float | None = None
    # Who asked this run to stand down, kept on the `idle` it ends with, so the
    # agent whose run was stopped can read who took the emulator and why.
    stop_by: Caller | None = None
    # Background work (`--yield`): it stands nobody down, and is lent rather
    # than stopped when anything else needs the emulator.
    yields: bool = False
    # Carried from record to record until the lender runs again or another
    # loan replaces it, so a lender that looks late still finds out.
    loan: Loan | None = None
    # The session between its commands, which no other session's claim cuts
    # into; code from before it drops the field when it writes the record.
    hold: Hold | None = None


NoteAction = Literal["list", "add", "done"]
# `incomplete` is an `add` without its text or a `done` without its number;
# `unread` an `add` or `done` given no revision, `stale` one given a revision
# the notes have moved past; `no_such_note` is a number that names no item in
# that village.
NoteOutcome = Literal["listed", "added", "done", "incomplete", "unread", "stale", "no_such_note"]


class NoteReport(BaseModel):
    """What `ai_coc note` left in the state file, and which branch it took."""

    model_config = ConfigDict(frozen=True)

    notes: Notes
    outcome: NoteOutcome
    # `notes.revision`, the one the next `add` or `done` has to be given.
    revision: str
    # The text `done` dropped.
    removed: str | None = None


class StateFile(BaseModel):
    """The whole state file: the emulator's lock, the upgrade watch, and the user's notes.

    The first two are two processes with nothing in common but the agents
    reading them: a command driving the emulator, and a watch sleeping on the
    timers while farming borrows and lends the emulator around it. Each is
    written only by its own process and by `ai_coc stop`, the notes only by
    `ai_coc note`, and a write of one section carries the others over as the
    file held them. A file written before the split was the emulator's record
    alone, and is read as that section, so a run of the old code still holding
    the emulator is not read as idle.
    """

    model_config = ConfigDict(frozen=True)

    emulator: RunnerState = Field(default_factory=RunnerState)
    watch: Watch = Field(default_factory=Watch)
    notes: Notes = Field(default_factory=Notes)

    @model_validator(mode="before")
    @classmethod
    def _before_the_split(cls, data: object) -> object:
        # Its `watch` was a record with no process behind it, so it is dropped
        # rather than carried over; `RunnerState` ignores the key. A file of
        # notes alone is a new one, which `_kept` builds when the file is gone.
        if isinstance(data, dict) and not data.keys() & {"emulator", "notes"}:
            return {"emulator": data}
        return data


def labelled(label: str) -> str:
    """A label reduced to what can safely be one part of a directory name.

    Anything that is not a letter, a digit, an underscore or a hyphen becomes a
    hyphen. A path separator getting through would put the run somewhere nobody
    goes looking, which is the failure the label exists to end rather than to
    reproduce in a new place.
    """
    return re.sub(r"[^\w-]+", "-", label, flags=re.UNICODE).strip("-")[:40]


def _cull_old_frames(keep: timedelta = timedelta(days=FRAME_RETENTION_DAYS)) -> int:
    """Delete the `frames/` of runs older than the window, and nothing else.

    Judged on the frames' own mtime rather than the run directory's, because
    `result.json` is written after the last frame and would keep a directory
    looking fresh for as long as anything else in it was still being touched.

    **Housekeeping never fails the run it rides on.** Whatever cannot be read or
    removed is left where it is and met again next time; a frame this could not
    delete is worth less than the run it would have taken down with it.

    **It answers how many runs lost their frames rather than logging it**, which
    is the long way round for a reason: this runs from `RunLog.open`, which is
    called *before* `configure_logging`, so a line written here would reach no
    handler at all on the CLI path. The count rides on the `RunLog` and is said
    out loud once the sinks exist. Saying it matters because this is the one
    destructive thing in the project — a session following a path out of an old
    report to a directory that is gone has otherwise no way to tell a cull from
    a bug, or a partial failure from a clean sweep.
    """
    cutoff = datetime.now(UTC) - keep
    try:
        runs = list(LOG_DIR.iterdir())
    except OSError:
        return 0
    culled = 0
    for run in runs:
        frames = run / "frames"
        try:
            stale = (
                frames.is_dir() and datetime.fromtimestamp(frames.stat().st_mtime, UTC) < cutoff
            )
        except OSError:
            continue
        if stale:
            shutil.rmtree(frames, ignore_errors=True)
            culled += 1
    return culled


class FrameLog(BaseModel):
    """Every frame one run keeps, written in one place and named in the log as it is written.

    Two kinds. A frame a command always keeps has a fixed name (`after`,
    `no_village`), because an agent goes looking for it by that name. A
    capture made while recording (`--debug`) and a heartbeat tick
    (`--shot-every`, `0007_tick`) are numbered across the whole run, the
    capture named for what it was asking (`0006_scout`), so the directory lists
    in the order the run saw the screen, and the `Saved frame` line lands among
    the lines saying what was read off it.

    The directory is made by the first write, so a run that keeps nothing
    leaves none behind.
    """

    directory: Path
    recording: bool = False

    # Locked because the heartbeat's thread takes numbers too.
    _count: int = PrivateAttr(default=0)
    _lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    # The controller and display of the command's latest capture, which is where
    # the heartbeat shoots: it starts with the command's first capture, and
    # follows a restart onto a new display without anybody telling it.
    _source: tuple[AdbController, DisplayTarget] | None = PrivateAttr(default=None)

    @property
    def source(self) -> tuple[AdbController, DisplayTarget] | None:
        """Where the command last captured from; None before its first capture."""
        return self._source

    def looked(self, adb: AdbController, display: DisplayTarget) -> None:
        """Remember where a capture was just taken."""
        self._source = (adb, display)

    def write(self, name: str, png: bytes) -> Path:
        """Keep one frame under `name`, recording or not."""
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{name}.png"
        path.write_bytes(png)
        logger.info("Saved frame %s", path.name)
        return path

    def record(self, label: str, png: bytes) -> None:
        """Keep one capture as the run's next numbered frame, when the run is recorded."""
        if self.recording:
            self.number(label, png)

    def number(self, label: str, png: bytes) -> None:
        """Keep one frame as the run's next numbered frame, recording or not."""
        with self._lock:
            self._count += 1
            self.write(f"{self._count:04d}_{label}", png)


class RunLog(BaseModel):
    """One execution's own directory: its log, its answer, and what it saw.

    This answers "what did *that* run do", which is the question anyone looking
    into a bad round actually has. A rotating `controller.log` used to sit
    beside it answering "what has this machine been doing"; it was removed
    because the directory names answer that already — they are `<when>-<what>`,
    so a listing is the history — and because `grep -r` across the run logs
    finds a pattern over a week while naming which run each hit came from,
    which a merged file cannot.

    It exists because the layout was a convention rather than a feature. The
    skills told a session to build this directory with shell redirection, so it
    existed only for the reader who could have built it anyway — a person
    running the CLI by hand got a rotating file and nothing else.

    `recording` is off by default because it is not free: the frames a loop
    reads are a PNG encode each on the emulator.
    """

    model_config = ConfigDict(frozen=True)

    directory: Path
    recording: bool = False
    # How many runs lost their frames to the cull that ran when this one opened.
    # It travels here because the cull happens before logging is configured; see
    # `_cull_old_frames`, and `cli.main` for where it is said.
    culled: int = 0

    @classmethod
    def open(cls, command: str, recording: bool = False, label: str = "") -> RunLog:
        """Make the directory a run about to start will write into.

        Named `<when>-<what>` so that a plain listing of the log directory reads
        as a history, which is what makes a run from three days ago findable
        without opening any of them. `label` adds a third part, because a
        session capturing evidence wants to find that one again afterwards and
        the alternative was inventing a path: measured on this machine, 20 of
        438 run directories had been hand-named, four of them ending in `.png`
        because somebody read a directory argument as a filename.

        Culling old frames rides here rather than in a command of its own, since
        nobody would remember to run one.
        """
        culled = _cull_old_frames()
        stamp = datetime.now().astimezone().strftime("%Y-%m-%d-%H%M%S")
        base = LOG_DIR / f"{stamp}-{command}{f'-{slug}' if (slug := labelled(label)) else ''}"
        # Two runs of the same command inside one second would otherwise land in
        # one directory, one `result.json` overwriting the other and both logs
        # interleaved. A shell loop over `ai_coc read` is how that really
        # happens, and it is the documented way to answer a misread question.
        directory = base
        attempt = 2
        while directory.exists():
            directory = base.with_name(f"{base.name}-{attempt}")
            attempt += 1
        directory.mkdir(parents=True)
        return cls(directory=directory, recording=recording, culled=culled)

    @property
    def log_path(self) -> Path:
        return self.directory / "run.log"

    @cached_property
    def frames(self) -> FrameLog:
        """The one writer of this run's `frames/`.

        Cached, because the run-wide numbering lives on it: a second instance
        would number from one again over the first one's files.
        """
        return FrameLog(directory=self.directory / "frames", recording=self.recording)

    def answer(self, text: str) -> None:
        """Keep a run's result beside the log that explains how it got there."""
        (self.directory / "result.json").write_text(text, encoding="utf-8")


class RunStarted(BaseModel):
    """A run's first line in `runs.jsonl`: what ran, for whom, from which code, and where it logs."""

    event: Literal["start"] = "start"
    log: Path
    command: str
    args: list[str]
    caller: Caller
    pid: int
    # When that process started, so a later process handed the same pid does
    # not read as this run (`commands._alive`).
    pid_created: float | None = None
    version: str
    # The checkout's commit, since a local install reports the same placeholder
    # version whatever it runs; None outside a git checkout.
    commit: str | None = None


class RunEnded(BaseModel):
    """A run's last line. A `start` with none after it is a run that was killed or crashed."""

    event: Literal["end"] = "end"
    exit: int
    seconds: float
    # The report's own outcome; an attack's is how its series ended.
    outcome: str | None = None
    # `result.json`, or None where it is too long to copy; an attack keeps its
    # ending and its last round, the others being on their own `round` lines.
    result: JsonValue = None


# How the emulator, or the upgrade watch, changed hands. `state.json` keeps only
# the latest of these, so who waited on, stood down or borrowed from whom was
# otherwise pieced together out of several runs' logs.
LockWhat = Literal["queued", "claimed", "asked_to_stand_down", "borrowed", "lent", "watch_taken"]


class LockEvent(BaseModel):
    """The emulator or the watch changing hands, as this run saw it."""

    event: Literal["lock"] = "lock"
    what: LockWhat
    # The other side: who this run waited on, stood down, borrowed from or lent to.
    other: Caller | None = None
    other_command: str = ""


class RoundEvent(BaseModel):
    """One round of an attack series: its report, the tactic it played, and the storages before it."""

    event: Literal["round"] = "round"
    round: int
    report: AttackReport
    # The only record of which tactic each round played: `--plan-out` keeps the
    # last round alone, `run.log` a one-line summary, and a drop is over inside
    # the gap between two frames. None for a round that ended before it had one.
    plan: AttackPlan | NightPlan | None = None
    holding: VillageStock | None = None
    capacity: StorageCapacity | None = None
    cart: CartReport | None = None


class ScoutKept(BaseModel):
    """One scout frame `ai_coc dataset scout` kept: the file, the loot on offer, and the village's own gold on it."""

    event: Literal["scout"] = "scout"
    frame: Path
    loot: LootOffer
    gold: int | None = None


class ScreenKept(BaseModel):
    """One pre-drop battle frame `ai_coc attack --screens` kept: the file, its village, and the builder base stage."""

    event: Literal["screen"] = "screen"
    frame: Path
    world: World
    stage: int | None = None


class StarsReset(BaseModel):
    """When the home village's daily bonus stars reset next, read off the attack menu."""

    event: Literal["stars_reset"] = "stars_reset"
    reset_at: datetime


# What a run that stood down on another device's login answered before the
# stand-downs became reports, kept to read those journal lines back.
SESSION_TAKEN_SENTENCE = "另一部裝置登入了這個帳號,沒有把登入搶回來"


class JournalLine(BaseModel):
    """One line of `runs.jsonl` as a reader takes it: which run, when, and what of it is read.

    The fields each event adds besides these are kept as extras, unread.
    """

    model_config = TOLERANT

    run: str
    at: datetime
    event: str
    command: str = ""
    log: Path | None = None
    # On a `start` line.
    caller: Caller = Field(default_factory=Caller)
    pid: int = 0
    pid_created: float | None = None
    # On a `lock` line.
    what: str = ""
    # On an `end` line.
    exit: int | None = None
    outcome: str | None = None
    result: JsonValue = None
    # On a `stars_reset` line.
    reset_at: datetime | None = None

    @model_validator(mode="before")
    @classmethod
    def _bare_stand_down(cls, data: object) -> object:
        # A command that stood down answered with a bare sentence and no
        # outcome until the stand-downs became reports.
        if (
            isinstance(data, dict)
            and data.get("event") == "end"
            and data.get("outcome") is None
            and data.get("result") == SESSION_TAKEN_SENTENCE
        ):
            return {**data, "outcome": "session_taken"}
        return data


class JournalRound(BaseModel):
    """One `round` line of `runs.jsonl` as `farmed` reads it.

    The storages, ceilings and cart beside the report are the ones a line
    written before the report carried them has; the plan is left among the
    extras, since an old line's need not parse as today's.
    """

    model_config = TOLERANT

    run: str
    at: datetime
    report: AttackReport
    holding: VillageStock | None = None
    capacity: StorageCapacity | None = None
    cart: CartReport | None = None


class FarmedReport(BaseModel):
    """What one session's farming came to over a stretch, every attack run of it summed.

    `by` and `since` are what was asked, either None where it was not;
    `started` and `ended` when its first attack run started and its last ended
    (its last round, for one still going), and `running` whether that last
    run holds the emulator now.
    """

    by: str | None = None
    since: datetime | None = None
    started: datetime | None = None
    ended: datetime | None = None
    running: bool = False
    villages: list[FarmedVillage] = Field(default_factory=list)


class TendedUpgrade(BaseModel):
    """One upgrade a session bought, as its `confirm` runs left it in the journal.

    `at` is when the run that pressed its price ended (the hire's, for a hire
    with no press before it). `item` is what that run was told it bought
    (`confirm --item`), or its `--mission` where it was told nothing. `price` and `resource` are what the sheet or the wall's button
    asked, None for a goblin hire with no priced press before it; `gems` is
    what an event's goblin was hired for to take the upgrade on.
    """

    at: datetime
    item: str
    price: int | None = None
    resource: SheetResource | None = None
    gems: int | None = None


class LostLogin(BaseModel):
    """Another device taking the login: when a run stood down on it, and when a later one got in again."""

    taken: datetime
    back: datetime | None = None


class TendedHelper(BaseModel):
    """One helper a session sent or stopped: when its `helper` run ended, which, and its job."""

    at: datetime
    action: HelperAction
    helper: HelperName
    item: str | None = None


class TendedConversion(BaseModel):
    """One conversion a session made with the Prospector: when its run ended, the two ores, and how each moved.

    `given` and `received` are the bars read before and after, None where the
    bars did not read after.
    """

    at: datetime
    give: Ore
    take: Ore
    given: int | None = None
    received: int | None = None


class TendedReport(BaseModel):
    """What one session did to the village besides farming over a stretch, off the journal alone.

    `by` and `since` are what was asked, either None where it was not.
    `upgrades` is each upgrade it confirmed, `boosts` when each clock tower
    boost it started began, `helpers` each helper it sent or stopped, `conversions`
    each conversion it made with the Prospector, and `lost` each time another
    device took the login from it, all oldest first.
    """

    by: str | None = None
    since: datetime | None = None
    upgrades: list[TendedUpgrade] = Field(default_factory=list)
    boosts: list[datetime] = Field(default_factory=list)
    helpers: list[TendedHelper] = Field(default_factory=list)
    conversions: list[TendedConversion] = Field(default_factory=list)
    lost: list[LostLogin] = Field(default_factory=list)


class JournalTimers(BaseModel):
    """The timers a `status` run's result carried, read back off the journal.

    `export` says whether they were read at all: an empty list beside anything
    but `exported` is a reading that failed, not one with nothing running.
    """

    model_config = TOLERANT

    export: str = ""
    exported_at: datetime | None = None
    timers: list[UpgradeTimer] = Field(default_factory=list)


class JournalConfirm(BaseModel):
    """Whether a `confirm` run paid a goblin or a wall, and when it pressed, read back off the journal.

    `pressed` is None on a line from before `confirm` recorded it.
    """

    model_config = TOLERANT

    goblin: JsonValue = None
    wall: JsonValue = None
    pressed: datetime | None = None


class Warned(BaseModel):
    """A WARNING or worse from any module, a crash's traceback included.

    A copy of a log record rather than a report, so `text` is that record's
    line as written.
    """

    event: Literal["warn"] = "warn"
    level: str
    logger: str
    text: str
    trace: str | None = None


JournalEvent = (
    RunStarted | RunEnded | LockEvent | RoundEvent | ScoutKept | ScreenKept | StarsReset | Warned
)


# How much to tear down before bringing the game back up. `none` is the ordinary
# case and the cheapest: `ensure_coc` starts whatever is not already running, so
# a village that is already up costs a couple of seconds. The other two are for
# a game or an emulator that is up but no longer answering, which nothing below
# can detect — only the person watching it can.
RestartScope = Literal["none", "game", "emulator"]


# The game's two villages. Supercell calls them the Home Village and the Builder
# Base; this project calls them day and night because that is what the player
# calls them, and because `builder` already means the workman here — the
# builder counter says which of the five are free, and a `world --builder`
# standing next to it would be read as belonging to that. So `builder` in a
# flag, a choice or an outcome is always the workman's slot: a command is told
# its village with `--day` or `--night`, and an outcome that names a village
# says `night` (`on_night`, `not_night`).
World = Literal["day", "night"]


class PlanChoice(BaseModel):
    """What an attack series plays, settled before the game is touched.

    `plan` is the one plan the series is handed, with the village it names
    (`world`) where `--plan` gave a file or the series counts stars. Otherwise
    the village the game is on picks from `settled`, where None asks Gemini each
    battle. `fallbacks` is what a village plays where Gemini is not asked,
    cannot be reached or fails: its configured plan, or the shipped default of a
    village configured for `ai`.
    """

    plan: AttackPlan | NightPlan | None = None
    world: World | None = None
    settled: dict[World, AttackPlan | NightPlan | None] = Field(default_factory=dict)
    fallbacks: dict[World, AttackPlan | NightPlan] = Field(default_factory=dict)

    @property
    def asks(self) -> bool:
        """Whether any battle of the series may ask Gemini for its plan."""
        return self.plan is None and None in self.settled.values()


# `too_few` is fewer than two saved exports inside the dates asked for.
GrowthOutcome = Literal["compared", "too_few"]


class LevelChange(BaseModel):
    """One kind of thing whose levels differ between two exports, counted per level.

    `section` is the export's, without the builder base's trailing `2`.
    """

    model_config = ConfigDict(frozen=True)

    world: World
    role: UpgradeRole
    section: str
    data_id: int
    zh: str | None = None
    before: dict[int, int]
    after: dict[int, int]


class GrowthReport(BaseModel):
    """What changed between the two saved exports `ai_coc growth` compared."""

    model_config = ConfigDict(frozen=True)

    tag: str = ""
    start: str = ""
    end: str = ""
    changes: list[LevelChange] = Field(default_factory=list)
    outcome: GrowthOutcome


# The buildings whose level gates another entity's levels, under the name
# `GameLevel.needs` gives each. A builder base entity's town hall is the builder
# hall and its laboratory the star laboratory; the pet house and the blacksmith
# are what the pet and equipment tables call their own `LaboratoryLevel` and
# `RequiredBlacksmithLevel`. The last seven train the troops, siege machines and
# spells, whose first level is unlocked by the one that trains each.
Hall = Literal[
    "town_hall",
    "laboratory",
    "hero_hall",
    "pet_house",
    "blacksmith",
    "builder_hall",
    "star_laboratory",
    "barracks",
    "dark_barracks",
    "siege_workshop",
    "spell_factory",
    "dark_spell_factory",
    "builder_barracks",
    "squad_barracks",
]
# The game's logic tables `ai_coc gamedata` reads, by file name. `character_items`
# is the hero equipment and `villager_apprentices` the helpers.
GameTable = Literal[
    "buildings",
    "traps",
    "characters",
    "spells",
    "heroes",
    "pets",
    "character_items",
    "villager_apprentices",
    "guardians",
    "upgrade_data",
]


class GameTableSpec(BaseModel):
    """How one of the game's logic tables is read into `GameEntity` rows.

    The tables agree on their layout and on little else: each names its level,
    price and requirement columns differently, and they disagree on which level
    a row's price buys, which `buys_own_level` records.
    """

    model_config = ConfigDict(frozen=True)

    table: GameTable
    # The class number for a table with no `GlobalID` column, whose ids are this
    # times a million plus the entity's position among the table's entities.
    prefix: int | None = None
    # None for a table that writes no level, whose rows count up from 1.
    level: str | None = None
    cost: str | None = None
    resource: str | None = None
    # What the time columns start with; each of `D`, `H`, `M` and `S` after it
    # that the table has is added up.
    time: str | None = None
    # True where a row's price buys that row's level (buildings, traps); False
    # where it buys the next one, so the last row's is blank.
    buys_own_level: bool = False
    # Requirement column -> the hall it names.
    needs: dict[str, Hall] = Field(default_factory=dict)
    # For a table whose first level is unlocked rather than bought: the column
    # holding the level of the building named in its `ProductionBuilding` that
    # unlocks it, which stands in for `needs` on that level, and the flag
    # columns that, any of them TRUE, mark a row that building does not unlock.
    unlock: str | None = None
    untrained: tuple[str, ...] = ()
    # For the helpers: the column holding each level's speed-up multiplier, and
    # the one naming the slot it speeds, written on an entity's first row.
    boost: str | None = None
    speeds: str | None = None
    # The column holding how many copies the game lets reach a level; 0 or
    # blank is no limit.
    upgradable: str | None = None
    # For a table that prices nothing itself: the column, written on an
    # entity's first row, naming the group of `upgrade_data` that does.
    upgrades: str | None = None


class GameLevel(BaseModel):
    """One level of one entity in the game's own tables.

    `needs` is the level each hall has to be at for this level to be bought,
    or, on a troop's or spell's first level, unlocked. `cost` (resource -> amount) and `time` (seconds) are what buying this level
    takes at **list price**: the gold pass and events discount upgrades, so what
    the build panel asks today can be less, and a level with no price written
    for it (level 1 of a troop, which is unlocked rather than bought) has an
    empty `cost` and no `time`. Resources are `gold`, `elixir` and `dark` (a
    builder base entity's `gold` and `elixir` are its own), `gems`, and the ores
    `shiny_ore`, `glowy_ore` and `starry_ore`; one the game adds later keeps the
    game's own name. `multiplier`, on a helper that speeds a slot, is the
    extra seconds of work per second this level adds to the job it works on.
    `upgradable` is how many copies of the entity the game lets reach this
    level, None for no limit (on 19.32.18 only the wall's level 20, at 150).
    """

    model_config = ConfigDict(frozen=True)

    lvl: int
    needs: dict[Hall, int] = Field(default_factory=dict)
    cost: dict[str, int] = Field(default_factory=dict)
    time: int | None = None
    multiplier: int | None = Field(default=None, exclude_if=_absent)
    upgradable: int | None = Field(default=None, exclude_if=_absent)


class GameEntity(BaseModel):
    """One building, trap, troop, spell, hero, pet, piece of equipment, helper or guardian.

    `data_id` is the number the village export writes as `data`. `zh` and `en`
    are the game's own Traditional Chinese and English names, None where the
    game has no text for it (unused and event variants). `max_lvl` is the
    highest level the table has, not how many it has: some builder base troops
    start above 1. `speeds` is the slot a helper speeds up, None for every
    other entity.
    """

    model_config = ConfigDict(frozen=True)

    data_id: int
    zh: str | None = None
    en: str | None = None
    world: World
    table: GameTable
    max_lvl: int
    levels: list[GameLevel]
    speeds: UpgradeRole | None = Field(default=None, exclude_if=_absent)


class GameEntities(BaseModel):
    """`data/game_data/<version>/entities.json`: every entity of one game version.

    `halls` is the data_id of each building `GameLevel.needs` names, so a
    requirement can be held against a village export's levels. `reading` is
    the `parsers.gamedata.READING` that built the file.
    """

    model_config = ConfigDict(frozen=True)

    game_version: str
    reading: int
    halls: dict[Hall, int]
    entities: list[GameEntity]


# How `ai_coc gamedata` came by its tables: `cached` found the installed
# version already extracted, `extracted` read it off the emulator now, and
# `fallback` could do neither and took the newest version kept on disk.
GameDataOutcome = Literal["cached", "extracted", "fallback"]


class GameDataReport(BaseModel):
    """Which version's tables are in use, where they are kept, and how they were come by.

    `installed` is the version the emulator reports, None when it could not be
    asked; under `fallback` a value different from `game_version` means the
    tables are behind the game. `tables` is the whole of them, for a caller in
    the code; it is left out of the answer, which would run to most of a
    megabyte.
    """

    outcome: GameDataOutcome
    installed: str | None
    directory: Path
    tables: GameEntities = Field(exclude=True, repr=False)

    @computed_field
    @property
    def game_version(self) -> str:
        return self.tables.game_version

    @computed_field
    @property
    def entities(self) -> int:
        return len(self.tables.entities)


class ScBitmap(BaseModel):
    """One textured polygon of a shape in a Supercell SC file: `count` points from `first` in the file's point list, cut from texture `texture`."""

    texture: int
    first: int
    count: int


class ScClip(BaseModel):
    """A movie clip: its children's ids, names and blend modes, how many elements each frame places, where its first frame's elements start, and its matrix bank."""

    children: list[int]
    names: list[str | None] = Field(default_factory=list)
    blends: list[int] = Field(default_factory=list)
    frames: list[int]
    elements: int
    bank: int


class ScTexture(BaseModel):
    """Where one of an SC file's textures comes from: a `.sctx` file beside it, by name, or the `.sctx` bytes the file carries itself."""

    file: str | None = None
    data: bytes | None = Field(default=None, repr=False)


class ScView(BaseModel):
    """How to draw an export: which frame the root clip plays, the frame each named child clip plays (any other plays its first), and the named children left out.

    Drawn with one, every child clip is drawn, however long, with its colour
    transform and blend mode; without one a child clip of
    `parsers.sc.RUNTIME_FRAMES` frames or more is left out and neither is
    drawn, as the card icons were checked.
    """

    frame: int = 0
    frames: dict[str, int] = Field(default_factory=dict)
    hidden: tuple[str, ...] = ()


class ScMovie(BaseModel):
    """What `parsers/sc.py` reads out of an SC version 6 file to draw its exports.

    `points` (x, y as floats, u, v as 16-bit fractions of the texture),
    `elements` (child, matrix, colour as 16-bit indices), each bank of
    `matrices` (six floats each) and of `colours` (seven bytes each) stay the
    file's own packed bytes, read where they are drawn.
    """

    exports: dict[str, int]
    shapes: dict[int, list[ScBitmap]]
    clips: dict[int, ScClip]
    points: bytes = Field(repr=False)
    elements: bytes = Field(repr=False)
    matrices: list[bytes] = Field(repr=False)
    colours: list[bytes] = Field(default_factory=list, repr=False)
    textures: int
    sources: list[ScTexture] = Field(default_factory=list)


# The folders `ai_coc dataset icons` sorts a village's battle cards into.
IconKind = Literal["troops", "super_troops", "spells", "siege_machines", "heroes", "event"]


class CardIcon(BaseModel):
    """A battle card the game's tables name an icon for: which village and folder it goes to, its names, and the exports drawing it and its hero ability."""

    world: World
    kind: IconKind
    name: str
    en: str | None
    zh: str | None
    data_id: int
    export: str
    ability: str | None = None


class IconFile(BaseModel):
    """One picture `dataset icons` wrote, by its path under the version's folder."""

    file: str
    world: World
    kind: IconKind
    ability: bool
    name: str
    en: str | None
    zh: str | None
    data_id: int
    export: str


class IconManifest(BaseModel):
    """`manifest.json` in a version's folder of `dataset icons`: every picture it holds and which game version drew them."""

    game_version: str
    icons: list[IconFile]


class IconsOptions(BaseModel):
    """What `ai_coc dataset icons` was asked: where to keep the version's folder."""

    folder: Path


# `collected` wrote the version's folder; `stale_tables` found no tables of the
# installed version to name the icons from; `no_icons` found no `sc/ui.sc` in
# the asset pack; `unwritable` could not write the folder.
IconsOutcome = Literal["collected", "stale_tables", "no_icons", "unwritable"]


class IconsReport(BaseModel):
    """What a `dataset icons` run wrote: the version's folder, how many pictures went into each, and the exports the file did not hold."""

    outcome: IconsOutcome
    game_version: str | None = None
    folder: Path | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    missing: list[str] = Field(default_factory=list)


# What a picture of `ai_coc dataset buildings` shows. Only `building` is meant
# as a detector's class; the others are drawn as clutter and backgrounds.
ArtKind = Literal["building", "wall", "trap", "obstacle", "decoration", "ground"]
# The tables `dataset buildings` and `dataset bubbles` name their pictures from.
ArtTable = Literal[
    "buildings",
    "traps",
    "obstacles",
    "village_backgrounds",
    "animations",
    "weapons",
    "special_abilities",
    "seasonal_defense_archetypes",
    "resources",
]
# The look a picture shows of its class: `base` is every named layer on its first
# frame; `turretNN` one of the turret's 16 directions, `empty` / `half` / `full`
# the resource layer's fill, each prefixed `alt_` in the alternate mode, or with
# the name of another mode the level is drawn in (a Spell Tower's spell, a
# Crafting Station's defence, a Revenge Tower's tier) and an underscore;
# `builder_out` a Builder's Hut without its turret; a wall's `post`, `link1`,
# `link2`, `link3` and `corner*` pieces.
ArtVariant = str


class ArtDefender(BaseModel):
    """The figures a tower carries on top (an Archer Tower's archer): the file and export of the character's idle pose, its scale, how many stand there, and how high, in hundredths of a tile, in each mode."""

    swf: str
    export: str
    scale: float = 1.0
    count: int = 1
    z: int
    alt_z: int | None = None


class ArtMode(BaseModel):
    """Another look a level is drawn in besides its own export: a Spell Tower's spell or a Crafting Station's defence, with the file, export and ground pad drawing it."""

    name: str
    swf: str
    export: str
    base: str | None = None


class ArtLooks(BaseModel):
    """What `dataset buildings` reads besides a building's own rows: each character's idle pose by name, each weapon's file and export by name and level, and every crafted defence's levels."""

    poses: dict[str, ArtDefender]
    weapons: dict[str, dict[int, tuple[str, str]]]
    crafted: list[ArtMode]


class ArtLevel(BaseModel):
    """One level of a thing `dataset buildings` draws: the file and export drawing it, the alternate mode's export where it has one, the ground pad under it, the figures on it and the other looks it is drawn in."""

    lvl: int
    swf: str
    export: str
    alt: str | None = None
    base: str | None = None
    defender: ArtDefender | None = None
    modes: list[ArtMode] = Field(default_factory=list)


class ArtLook(BaseModel):
    """One picture `dataset buildings` draws of a class: its variant's name, the mode whose export and pad it draws, and how the export is drawn."""

    variant: ArtVariant
    mode: ArtMode
    view: ScView


class ArtItem(BaseModel):
    """A building, wall, trap, obstacle, decoration or ground the game's files draw, with its names, data id, footprint in tiles and every level."""

    world: World
    kind: ArtKind
    name: str
    en: str | None = None
    zh: str | None = None
    data_id: int | None = None
    footprint: tuple[int, int] | None = None
    levels: list[ArtLevel]


class ArtImage(BaseModel):
    """One picture `dataset buildings` wrote, by its path under the version's folder.

    `class_id` names the look it shows, one per run of levels that draw the
    same (`levels`, first and last); `anchor` is the pixel of the export's
    origin, which for a building, wall, trap, obstacle and decoration is its
    footprint's back (top) corner.
    """

    file: str
    world: World
    kind: ArtKind
    name: str
    en: str | None
    zh: str | None
    data_id: int | None
    class_id: str
    levels: tuple[int, int]
    variant: ArtVariant
    footprint: tuple[int, int] | None
    anchor: tuple[int, int]
    export: str


class ArtManifest(BaseModel):
    """`manifest.json` in a version's folder of `dataset buildings`: every picture, the game version and how many file units one tile spans across."""

    game_version: str
    tile_units: int
    images: list[ArtImage]


class BuildingsOptions(BaseModel):
    """What `ai_coc dataset buildings` was asked: where to keep the version's folder."""

    folder: Path


# `collected` wrote the version's folder; `stale_tables` found no tables of the
# installed version to name the pictures from; `no_art` found none of the
# sprite files the tables name, or drew nothing from them; `unwritable` could
# not write the folder.
BuildingsOutcome = Literal["collected", "stale_tables", "no_art", "unwritable"]


class BuildingsReport(BaseModel):
    """What a `dataset buildings` run wrote: the version's folder, how many looks and pictures of each village and kind, and the exports nothing drew."""

    outcome: BuildingsOutcome
    game_version: str | None = None
    folder: Path | None = None
    classes: dict[str, int] = Field(default_factory=dict)
    images: dict[str, int] = Field(default_factory=dict)
    missing: list[str] = Field(default_factory=list)


# Which village an overhead bubble belongs to (`shared` appears on both).
BubbleWorld = Literal["day", "night", "shared"]
# What an overhead bubble of `ai_coc dataset bubbles` signals over a building.
BubbleKind = Literal["collector", "marker", "notice", "event", "bar", "text_bubble"]


class BubbleSpec(BaseModel):
    """One overhead bubble `dataset bubbles` draws: where it is filed, its names, the sprite file and export drawing it, and any hidden child layers."""

    world: BubbleWorld
    kind: BubbleKind
    stem: str
    class_id: str
    name: str
    en: str | None = None
    zh: str | None = None
    full: bool = False
    swf: str
    export: str
    hidden: tuple[str, ...] = ()


class BubbleImage(BaseModel):
    """One overhead bubble picture `dataset bubbles` wrote, by its path under the version's folder."""

    file: str
    world: BubbleWorld
    kind: BubbleKind
    class_id: str
    name: str
    en: str | None
    zh: str | None
    full: bool
    swf: str
    export: str
    hidden: tuple[str, ...] = ()
    anchor: tuple[int, int]
    size: tuple[int, int]


class BubbleManifest(BaseModel):
    """`manifest.json` in a version's folder of `dataset bubbles`: every picture it holds and which game version drew them."""

    game_version: str
    bubbles: list[BubbleImage]


class BubblesOptions(BaseModel):
    """What `ai_coc dataset bubbles` was asked: where to keep the version's folder."""

    folder: Path


# `collected` wrote the version's folder; `stale_tables` found no tables of the
# installed version to name the bubbles from; `no_bubbles` found none of the
# sprite files with all their textures, or drew nothing from them; `unwritable`
# could not write the folder.
BubblesOutcome = Literal["collected", "stale_tables", "no_bubbles", "unwritable"]


class BubblesReport(BaseModel):
    """What a `dataset bubbles` run wrote: the version's folder, how many pictures went into each village and kind, and the exports nothing drew."""

    outcome: BubblesOutcome
    game_version: str | None = None
    folder: Path | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    missing: list[str] = Field(default_factory=list)


# What `ai_coc search --section` lists, one per place a village's things are
# upgraded: the build panel's four tabs and the Helper Hut. `builder` and `lab`
# are the slots `UpgradeRole` names, with everything upgraded through them.
SearchSection = Literal["builder", "lab", "pets", "equipment", "helpers"]

# How `ai_coc search` ended. `no_tables` is no game tables kept for a name or
# data_id to be searched in, `no_export` no saved export to list, `close` no
# name containing the query, so the hits are the names nearest it, and
# `no_match` nothing left by the query and the filters, near names included.
SearchOutcome = Literal["found", "close", "no_match", "no_tables", "no_export"]


class SearchUpgrade(BaseModel):
    """One of the player's copies being upgraded from `lvl`, finishing at `done_at`.

    `extra` is the job of an event's goblin builder or researcher.
    """

    model_config = ConfigDict(frozen=True)

    lvl: int | None
    done_at: str | None
    extra: bool = False


class SearchNeed(BaseModel):
    """One hall the first level of a troop or spell the village lacks needs.

    `zh` is the game's name for the hall's building, `lvl` the level it needs,
    and `village` the village's level of it in the newest export, 0 for none.
    """

    model_config = ConfigDict(frozen=True)

    hall: Hall
    zh: str | None = None
    lvl: int
    village: int


class SearchNext(NextUpgrade):
    """One next upgrade a data_id's rows lead to, at list price, and how many copies it is open to.

    `ready` is how many can start it now: one level below it, nothing running
    on them. `waiting` is how many get there once the upgrade running on them
    is done. Both are 0 where the village's halls do not allow it yet.
    `upgradable` is how many copies the game lets reach the level, None for no
    limit, and `room` how many more it lets, past those at or above it and
    those upgrading into it; `ready` and then `waiting` never exceed `room`.
    """

    ready: int = 0
    waiting: int = 0
    upgradable: int | None = None
    room: int | None = None


class LevelsTotal(BaseModel):
    """Every level from `start` to `cap` bought one after another on one copy, at list price.

    `cap` is `max_lvl` unless `held`: then the hall's `limited_lvl`, or the
    level below one the game lets no more copies reach. `time` is
    the levels' times added up, serial time on one slot with no speed-up, and
    None where a priced level has none (hero equipment).
    """

    model_config = ConfigDict(frozen=True)

    start: int
    cap: int
    held: bool
    cost: dict[str, int]
    time: int | None


class SearchHit(BaseModel):
    """One data_id `ai_coc search` matched: what the game's tables say of it, and the player's rows of it.

    The names, `table`, `max_lvl` and `levels` are the tables'; a data_id they
    lack takes its names and `max_lvl` from its rows and has no `table` or
    `levels`. `world` is the village its rows sit in, or the tables' for one
    the village lacks, `kind` the export's section it sits in (`heroes`,
    `units`, `siege_machines` …), or would for one the village lacks, and
    `section` the `SearchSection` it is listed under, or `kind` for a section
    this code has not heard of.
    `levels` is every level's `needs`, `cost` and `time`
    at list price. The rest is the newest export: `count` copies in all,
    `owned` how many stand at each level (a row with no level counts only in
    `count`), `upgrading` each copy being upgraded, soonest first, `next` each
    different next upgrade the rows lead to, lowest level first, and
    `ready_at` when a helper can next be sent. `count` 0 is one the newest
    export does not hold, or every hit when no export is saved
    (`SearchReport.exported_at` None); `unlock` is what the first level of a
    troop, siege machine or spell it does not hold needs.
    `to_cap` is what the levels from each of `next` to the cap ask in all, or
    for one the village lacks from its first level to the cap its halls allow,
    the whole way where no export was read; none for one already at its cap.
    `rows` is every row as the export has it, only under `--rows`.
    """

    data_id: int
    zh: str | None = None
    en: str | None = None
    world: World
    kind: str
    section: str
    table: GameTable | None = None
    max_lvl: int | None = None
    levels: list[GameLevel] = Field(default_factory=list)
    count: int = 0
    owned: dict[int, int] = Field(default_factory=dict)
    unlock: list[SearchNeed] = Field(default_factory=list)
    limited_lvl: int | None = None
    upgrading: list[SearchUpgrade] = Field(default_factory=list)
    next: list[SearchNext] = Field(default_factory=list)
    to_cap: list[LevelsTotal] = Field(default_factory=list)
    ready_at: str | None = None
    rows: list[ExportRow] | None = None


class SearchOptions(BaseModel):
    """What one `ai_coc search` was asked, each part narrowing the same list.

    `query` is a data_id or a piece of a name, `section` a `SearchSection` or
    `all` for every one, `world` is `--day` or `--night`, `skip_max_lvl`
    leaves out what stands at its last level, and `every_row` lists each row
    of the export where the default sums one data_id's rows up. An empty
    query and a None narrow nothing.
    """

    model_config = ConfigDict(frozen=True)

    query: str = ""
    section: SearchSection | Literal["all"] | None = None
    world: World | None = None
    skip_max_lvl: bool = False
    every_row: bool = False


class SearchReport(BaseModel):
    """What `ai_coc search` answers: what it was asked, in which tables and export it looked, and what it found.

    `query`, `section`, `world` and `skip_max_lvl` are `SearchOptions`' as
    asked. `game_version` is the tables searched and `exported_at` the export
    the player's rows come from, each None where none is kept. `paid` and
    `timed` are `StatusReport`'s, what the newest purchases paid against list.
    """

    query: str
    section: SearchSection | Literal["all"] | None = None
    world: World | None = None
    skip_max_lvl: bool = False
    outcome: SearchOutcome
    game_version: str | None = None
    tag: str | None = None
    exported_at: str | None = None
    hits: list[SearchHit] = Field(default_factory=list)
    paid: dict[World, PaidShare] = Field(default_factory=dict)
    timed: dict[World, PaidShare] = Field(default_factory=dict)


# Whose slot an upgrade used, as `ai_coc turnaround` counts it, in the user's
# words: 王, 實驗室, 建築, and the pet house beside them.
TurnaroundGroup = Literal["hero", "lab", "building", "pet"]
# `none` is no confirm in the journal that pairs with a timer.
TurnaroundOutcome = Literal["counted", "none"]


class TurnaroundSample(BaseModel):
    """One upgrade: from the timer `status` read running out to the confirm that bought the next level."""

    model_config = ConfigDict(frozen=True)

    pressed: datetime
    group: TurnaroundGroup
    world: World
    name: str | None = None
    seconds: float


class TurnaroundReport(BaseModel):
    """Every sample `ai_coc turnaround` paired, oldest first."""

    model_config = ConfigDict(frozen=True)

    samples: list[TurnaroundSample] = Field(default_factory=list)
    outcome: TurnaroundOutcome


# The counters a village draws, named for what each one counts. `lab` is the
# research slots — on the home village two research jobs have been seen running
# side by side — and `builder` the workmen.
PlateRole = Literal["lab", "builder"]


class Pinch(BaseModel):
    """One two-finger gesture along a row: each finger's distance from `centre` at either end.

    The game zooms about the point between the fingers, so `centre` is the
    pixel that stays put, and `far / near` is how much one gesture zooms.
    """

    model_config = ConfigDict(frozen=True)

    near: int
    far: int
    centre: tuple[int, int]


class Crossing(BaseModel):
    """How to reach one village's boat, and where it sits once the camera stops.

    `start` and `drift` are one drag of the map, repeated until the camera is
    clamped at the corner the boat is moored in; `spots` are the places to tap
    for it from that view, tried in turn. There is more than one because nothing
    recognises the boat itself — it is a sprite the game dresses up for events —
    so a miss and a hit look the same until the world is read again.

    `marked` is whether the marker the game floats over the boat is in view
    from there, and so is looked for ahead of `spots`, which were measured on
    one scenery and miss on another.
    """

    model_config = ConfigDict(frozen=True)

    start: tuple[int, int]
    drift: tuple[int, int]
    spots: tuple[tuple[int, int], ...]
    marked: bool


class Sailing(BaseModel):
    """Where one crossing left the game, and whether the boat took its tap and stayed.

    `ignored` is the one failure a restart of the game answers (#665): the
    marker over the boat was read and tapped, and the village it was tapped on
    is still up. A camera that never parked, or measured spots that may have
    missed, are not that.
    """

    model_config = ConfigDict(frozen=True)

    world: World | None
    ignored: bool = False


# How one `world` command ended. `here` is a read, or a crossing already at its
# destination; `crossed` and `crossing_failed` are the two halves of a sail.
# **`no_village` and `no_display` are separated because the answer differs**:
# one is a screen to clear or wait out, the other is a game with no window yet,
# which `ai_coc launch` is the command for.
WorldOutcome = Literal["here", "crossed", "crossing_failed", "no_village", "no_display"]


class WorldReport(BaseModel):
    """Which village one `world` command found, and which one it left the game on.

    `found` and `world` differ only when the command was asked to cross, which is
    the whole answer to "did anything happen": a command that was already where
    it was asked for taps nothing at all.

    Both are optional because "no village is on screen" is a real answer here
    rather than an error, and it is a different one from either village.

    `restarted` is whether the boat ignored its tap and the game was restarted
    for a second crossing, which `outcome` then answers for: `no_village` when
    the restarted game showed none to sail from.
    """

    model_config = ConfigDict(frozen=True)

    found: World | None
    world: World | None
    crossed: bool = False
    restarted: bool = False
    outcome: WorldOutcome


LaunchOutcome = Literal["at_village", "no_village", "stopped"]


class LaunchReport(BaseModel):
    """Which instance one `launch` command left the game running on.

    There is deliberately no "is it running now" field: `ensure_coc` either
    returns an instance with the game up or raises, so such a field could only
    ever read True and would say nothing. `was_running` is the answer that is
    actually worth having — whether this command found the game already up or
    had to bring it there, which is the difference between a cold machine and
    a wasted call.
    """

    model_config = ConfigDict(frozen=True)

    index: int
    serial: str
    was_running: bool
    # Which scope was asked for, which nothing else on the report says and the
    # sentence used to: "已重開部落衝突" against "已重開模擬器與部落衝突" is the
    # difference between a game restarted under a live emulator and both.
    restart: RestartScope = "none"
    # Whether the village really came up and the camera was put back at the far
    # zoom, which is a different question from whether the process is running:
    # `ensure_coc` is satisfied by a pid, and a game still on its loading screen
    # answers every command by silently missing whatever it aimed at. `stopped`
    # is an `ai_coc stop` that landed while it waited.
    outcome: LaunchOutcome

    @computed_field
    @property
    def at_village(self) -> bool:
        """Whether the village came up, which is what the skills check."""
        return self.outcome == "at_village"


# How one `donate` run ended. `nobody_asking` is the ordinary one and costs
# almost nothing, which is what this loop is written to be: donating cannot be
# done on demand, somebody else has to ask first.
DonateOutcome = Literal[
    "donated", "dry_run", "nobody_asking", "nothing_given", "panel_shut", "no_village", "on_night"
]


class DonateReport(BaseModel):
    """What one `donate` run gave away.

    `gifts` is where each tap landed rather than what it gave, because nothing on
    the panel names a troop. `offered` is how many cards stood in colour at the
    richest point, which is what a dry run has to report instead.
    """

    gifts: list[tuple[int, int]] = Field(default_factory=list)
    offered: int = 0
    outcome: DonateOutcome


class GameDialog(BaseModel):
    """The game's own yes/no panel, which very different questions all share.

    Both buttons come back because which one to press is the caller's to decide
    and the two are not interchangeable: 升級城牆 and 確定退出遊戲嗎 are drawn as
    the same panel with 確定 in the same green in the same place, so a caller
    that reached for 確定 by reflex would sooner or later close the game.
    """

    model_config = ConfigDict(frozen=True)

    confirm: tuple[int, int]
    cancel: tuple[int, int]


SheetResource = Literal["gold", "elixir", "dark"]


class SheetOffer(BaseModel):
    """What the green 確認 on an upgrade sheet asks for.

    Only ever a resource: the same button priced in gems is 立即完成 on a
    running upgrade's sheet, and a reader answering that one too would hand
    `confirm` the one tap it exists to refuse.
    """

    model_config = ConfigDict(frozen=True)

    price: int
    resource: SheetResource
    # Where the button that price was read off sits, which is the one place
    # `confirm` may tap: the sheet's other 確認, priced in a magic item, sits
    # beside it.
    point: tuple[int, int]
    # False when the price is written in red: the game's way of saying the
    # village cannot pay, and a tap there opens the gem shop for the rest.
    affordable: bool = True


class GoblinOffer(BaseModel):
    """What an event's goblin builder asks to be hired for, in gems, and where its button is."""

    model_config = ConfigDict(frozen=True)

    gems: int
    point: tuple[int, int]


class PanelWallMenu(BaseModel):
    """The two price buttons a selected wall shows beside the open build panel.

    Each is read the way a sheet's button is, price, resource and whether it is
    written in red, because `confirm --pay` presses one of them itself.
    """

    model_config = ConfigDict(frozen=True)

    gold: SheetOffer
    elixir: SheetOffer


ConfirmOutcome = Literal[
    "confirmed",
    "no_sheet",
    "not_a_resource",
    "price_mismatch",
    "cannot_afford",
    "refused_by_game",
    "sheet_stayed",
    "unexpected",
    "no_wall_menu",
    "sheet_disagrees",
    "no_confirmation",
    "no_goblin",
    "goblin_offered",
]


class ConfirmReport(BaseModel):
    """What `confirm` read off the sheet, whether it tapped, and what came up.

    `asked` is the price the agent read off the panel row and `offer` what the
    button itself says; the tap happens only when the two agree. Whether the
    storage really moved is read off `frame` by the agent, which saw the
    storages before it opened the sheet. `wall` is the wall menu's button a
    `--pay` run read and pressed first, and `offer` then the sheet that button
    raised, if it raised one rather than the batch's dialog. `goblin` is the
    goblin builder's prompt a `--goblin` run read, `asked` then being gems,
    or the one a plain run's press raised (`goblin_offered`), None there when
    its gems did not read.
    `item` is what the agent said it was buying (`--item`), kept for
    `ai_coc tended`, since nothing on the sheet but its price is read.
    `pressed` is when its first tap went, None where it pressed nothing;
    `turnaround` and `status` read it off the journal, which outlives `logs/`.
    """

    model_config = ConfigDict(frozen=True)

    asked: int
    offer: SheetOffer | None = None
    wall: SheetOffer | None = None
    goblin: GoblinOffer | None = None
    outcome: ConfirmOutcome
    frame: Path
    item: str | None = None
    pressed: datetime | None = None


class ListPriceReport(BaseModel):
    """What `ai_coc listprice` recorded: that the village's build panel asks list price from now on.

    Its journal line ends every discount `status` scales the next levels by
    on that village, as a purchase at list price would.
    """

    world: World


class DonateOptions(BaseModel):
    """What one `donate` command was told to do."""

    # Walk the whole path and stop before the tap that gives anything away,
    # because the panel confirms nothing.
    dry_run: bool = False
    # 0 gives until the request is full or the village has nothing left.
    rounds: int = 0


# Why a frame gave no lattice: the field model is not installed, the map shows
# fewer than three of its edges (a whole pair among them), the fitted period is
# off the far zoom, or the fitted map overlaps the model's poorly.
LatticeGap = Literal["no_model", "no_edges", "off_scale", "poor_fit"]


class MapDiamond(BaseModel):
    """A square of the map as its four corners on screen, which can lie off it."""

    model_config = ConfigDict(frozen=True)

    left: tuple[float, float]
    top: tuple[float, float]
    right: tuple[float, float]
    bottom: tuple[float, float]


class Lattice(BaseModel):
    """A village's tile lattice fitted on one battle frame (`parsers.ground.fit_lattice`).

    Lines run along `u = y - 0.75x` and `v = y + 0.75x`. Tile corner (i, j)
    sits at `u = u0 - i * period`, `v = v0 + j * period`: i counts from the
    bottom-left edge (0) to the top-right one (50 at home, 34 on the builder
    base), j from the top-left edge (0) to the bottom-right one, so (0, 0) is
    the left corner, (50, 0) the top, (50, 50) the right and (0, 50) the bottom.
    """

    model_config = ConfigDict(frozen=True)

    period: float
    u0: float
    v0: float
    world: World = "day"

    @property
    def tiles(self) -> int:
        """How many tiles the map spans each way."""
        return MAP_TILES if self.world == "day" else NIGHT_TILES

    def at(self, i: float, j: float) -> tuple[float, float]:
        """Tile corner (i, j) on screen; fractions land inside a tile."""
        u = self.u0 - i * self.period
        v = self.v0 + j * self.period
        return ((v - u) / 1.5, (u + v) / 2)

    def tile_of(self, x: float, y: float) -> tuple[float, float]:
        """The (i, j) a point on screen sits at, the inverse of `at`."""
        return ((self.u0 - (y - 0.75 * x)) / self.period, ((y + 0.75 * x) - self.v0) / self.period)

    def diamond(self, low: int, high: int) -> MapDiamond:
        """The square from line `low` to line `high` both ways."""
        return MapDiamond(
            left=self.at(low, low),
            top=self.at(high, low),
            right=self.at(high, high),
            bottom=self.at(low, high),
        )

    @computed_field
    @property
    def tile_width(self) -> float:
        """One tile across on screen, in px; a tile is three quarters of that down."""
        return self.period / 0.75

    @computed_field
    @property
    def map(self) -> MapDiamond:
        """The whole map."""
        return self.diamond(0, self.tiles)

    @computed_field
    @property
    def buildable(self) -> MapDiamond | None:
        """The home village's 44-tile square buildings stand in; None on the builder base, built across its whole map."""
        return self.diamond(BUILD_INSET, MAP_TILES - BUILD_INSET) if self.world == "day" else None


class LatticeFit(BaseModel):
    """Fitting the lattice on one frame: what it found, and what it measured on the way (`parsers.ground.fit_lattice`)."""

    found: Lattice | LatticeGap
    # How many of the map's four edges the model's map showed.
    edges: int = 0
    # How well the fitted map overlaps the model's, 0 to 1; None where no map was fitted.
    iou: float | None = None


class FieldLabels(BaseModel):
    """What coc-vision wrote beside the field model: the planes it answers, by name, and the picture it takes."""

    model_config = TOLERANT

    task: str
    channels: list[str]
    # Height and width.
    image_size: tuple[int, int]


# The red-line fit (`parsers.lattice`), `ai_coc lattice`'s offline labeller.
# How it chose the period: the red line alone, where no other period fits it
# nearly as well and the lawn agrees; the lawn checker among several the line
# fits as well; or the one of those whose runs span exactly the 46 tiles a
# village built to the edge gives.
LatticePeriodBy = Literal["alone", "checker", "span"]
# How line 0 was placed along one direction: the red runs reaching lines 2 and
# 48 fix it, otherwise the lawn's change across lines 3 and 47 decides, which
# can be a tile or two out where the scenery draws no buildable square.
LatticeAnchor = Literal["red_line", "lawn_edge"]
# Why a frame gave no lattice: too little straight red line, no period the
# line fits, several periods it fits with nothing on the frame to choose, or
# runs spanning too few tiles to be a village's.
RedLatticeGap = Literal["little_line", "no_period", "open_period", "short_line"]


class RedLattice(Lattice):
    """A lattice the red-line fit settled (`parsers.lattice.fit_lattice`), and how it settled each part."""

    period_by: LatticePeriodBy
    anchor_i: LatticeAnchor
    anchor_j: LatticeAnchor
    # The outermost lines the red line's straight runs lie on, each way.
    red_i: tuple[int, int]
    red_j: tuple[int, int]


class LatticeCandidate(BaseModel):
    """One period the red line fits, as the red-line fit weighed it."""

    model_config = ConfigDict(frozen=True)

    period: float
    # How sharply the run pixels pile up at multiples of the period, both directions added, 0 to 2.
    comb: float
    # The share of run pixels outside the 46-tile window holding most of them, the worse direction.
    lost: float
    # How many lines the runs kept span along u (i) and along v (j).
    spans: tuple[int, int]
    # How strongly the lawn alternates cell by cell on it; None for a candidate
    # too far below the best comb, or losing too many pixels, to be weighed.
    checker: float | None


class RedLatticeFit(BaseModel):
    """The red-line fit on one frame: what it found, and what it measured on the way (`parsers.lattice.fit_lattice`)."""

    found: RedLattice | RedLatticeGap
    # The looser stroke test took the colour test's place.
    loose: bool
    # Stroke pixels on a straight run along u and along v.
    run_pixels: tuple[int, int]
    candidates: list[LatticeCandidate] = []
    # For the period taken, along u and along v: the share of every run pixel
    # within 1.5 px of a line, and those pixels' RMS distance to it in px.
    on_line: tuple[float, float] | None = None
    residual: tuple[float, float] | None = None
    # How many places for line 0 the red runs left along i and along j; one is `red_line`.
    offsets: tuple[int, int] | None = None


# `night`: a frame its folder's `worlds.tsv` files under the builder base, not
# read; `unreadable`: a file that does not open as a 1600x900 picture.
LatticeFrameOutcome = Literal["fitted", "night", "unreadable", RedLatticeGap]


class LatticeFrame(BaseModel):
    """One frame `ai_coc lattice` was given, and what the red-line fit found on it."""

    path: Path
    outcome: LatticeFrameOutcome
    # The village its folder's `worlds.tsv` names; None where none does, read as a home village frame.
    world: World | None = None
    fit: RedLatticeFit | None = None
    # The lattice drawn on the frame, with `--draw`, in this run's own `frames/`.
    drawn: Path | None = None


class LatticeReport(BaseModel):
    """What `ai_coc lattice` read: every frame in the order walked; `no_frames` where the paths named none."""

    outcome: Literal["read", "no_frames"]
    frames: list[LatticeFrame] = []


class TileFlank(BaseModel):
    """A plan's troop line on one battle: straight along its edge, just outside the ground the game refuses there.

    Depths count tiles in from the map's edge on that side: `refused` is the
    outermost refused ground the field model read on the plan's stretch,
    `depth` the line the troops go on. Between the map's edge and the refused
    ground is ground a drop is taken on.
    """

    model_config = ConfigDict(frozen=True)

    lattice: Lattice
    span: TileSpan
    refused: float
    depth: float

    def at(self, depth: float, along: float) -> tuple[float, float]:
        """A point `depth` tiles in from this side's edge and `along` it, on screen."""
        return self.lattice.at(*side_tile(self.span.side, depth, along, self.lattice.tiles))

    def band(self) -> list[tuple[float, float]]:
        """The ground between the map's edge and the refused ground over the plan's stretch, as four corners on screen."""
        start, end = self.span.start, self.span.end
        return [
            self.at(0, start),
            self.at(0, end),
            self.at(self.refused, end),
            self.at(self.refused, start),
        ]


class DrawOptions(BaseModel):
    """What one `ai_coc draw` was asked to draw, and on which frame."""

    model_config = ConfigDict(frozen=True)

    # The frame itself, or the attack run whose newest battle kept one: its
    # directory, its name or its `--label`.
    png: Path | None = None
    run: Path | None = None
    # How far the battle camera had been dragged when `png` was taken; a run's
    # own log says so for the frame it kept.
    camera: tuple[int, int] = (0, 0)
    # A plan by name (`plans.NAMES`) or by path; None is the settings file's
    # plan for `world`.
    plan: str | None = None
    world: World = "day"
    # A second plan whose own marks are drawn in white dashes, to hold `plan` against.
    against: str | None = None
    # Draw the plan without the grid or the grid without a plan; None draws both.
    # `lattice` draws the fitted tile lattice alone, of `world`'s map.
    only: Literal["plan", "grid", "lattice"] | None = None
    # A later frame of the same battle to paint on instead, to see where the
    # army stood against the grid and the plan read off the frame above.
    on: Path | None = None


# `no_lattice`: the lattice was asked for and the frame did not settle it
# (`DrawReport.lattice_gap` says why), which draws nothing.
DrawOutcome = Literal["drawn", "no_frame", "no_lattice"]


class DrawReport(BaseModel):
    """What `ai_coc draw` drew: the picture, and the same facts as numbers."""

    outcome: DrawOutcome
    image: Path | None = None
    frame: Path | None = None
    # The later frame of the same battle the marks were painted on, when one was asked for.
    on: Path | None = None
    # How far the battle camera had been dragged when the frame was taken.
    camera: tuple[int, int] = (0, 0)
    # The plan drawn and the village it is for; None for the grid alone.
    plan: str | None = None
    world: World | None = None
    against: str | None = None
    # What was asked for alone (`--only`); None is both the plan and the grid.
    only: Literal["plan", "grid", "lattice"] | None = None
    # None with a grid asked for is the builder base, which gets no grid, or a
    # frame the field model fits no lattice on or reads no refused ground on.
    grid: BaseGrid | None = None
    tactic: PlannedTactic | None = None
    # A plan naming tiles is drawn on the lattice the field model fitted, in
    # the grid's place; a plan in screen points keeps the grid it is named on.
    on_lattice: bool = False
    lattice: Lattice | None = None
    lattice_gap: LatticeGap | None = None


class ModelInput(BaseModel):
    """The picture size a model takes, as its label file states it: the whole screen resized to it."""

    model_config = TOLERANT

    height: int
    width: int


class ModelClass(BaseModel):
    """One class a model answers, in the order of its output: what it is, its village and its kind."""

    model_config = TOLERANT

    key: str
    en: str
    # None on the few overhead bubbles the game's tables name in English only.
    zh: str | None
    world: World
    # As coc-vision names it: `troops`, `super_troops`, `spells`,
    # `siege_machines`, `heroes`, `event`, `building` and `bubble`.
    kind: str


class ModelOutput(BaseModel):
    """How a model's outputs are read, as its label file states it."""

    model_config = TOLERANT

    # The least score (the model's confidence that a picture is there times the
    # class's softmax) of a find that counts as a picture.
    score_threshold: float


class ModelLabels(BaseModel):
    """The label file coc-vision's export writes beside a model (`village_v7.labels.json` for the village model)."""

    model_config = TOLERANT

    game_version: str
    input: ModelInput
    output: ModelOutput
    classes: list[ModelClass]


# `detected` looked over the frame, whether or not it found anything;
# with `--find`, `found` and `not_found` say whether the target was on it, and
# `unknown_target` that no class in the label file carries that name;
# `no_model` found the model's two files missing from `models`; `no_frame`
# found no file at `--frame`.
DetectOutcome = Literal["detected", "found", "not_found", "unknown_target", "no_model", "no_frame"]


class Detection(BaseModel):
    """One thing `ai_coc detect` found on the screen: where, what, and how sure."""

    # Left, top, right and bottom, in 1600x900 screen pixels.
    box: tuple[int, int, int, int]
    key: str
    en: str
    zh: str | None
    world: World
    kind: str
    # The model's confidence that a picture is there times its softmax over the
    # classes kept, at the one named.
    score: float
    # A battle card's `xN`, read as the attack loop reads it, for a box on the
    # card row alone; None elsewhere, or where there is no count or it would
    # not read.
    count: int | None = None

    @computed_field
    @property
    def centre(self) -> tuple[int, int]:
        """The middle of the box, where `detect --tap` presses."""
        left, top, right, bottom = self.box
        return (left + right) // 2, (top + bottom) // 2


class DetectReport(BaseModel):
    """What `ai_coc detect` found: the frame, the picture of it with every box drawn, the village whose classes were kept, and each thing found.

    With `--find`, `found` holds only the target's matches and the picture
    only their boxes, and with `--tap` `press` is the tap on the best one's
    centre.
    """

    outcome: DetectOutcome
    target: str | None = None
    press: PressReport | None = None
    # Where the model's two files are looked for.
    models: Path
    frame: Path | None = None
    annotated: Path | None = None
    # None keeps both villages' classes: no `--day` or `--night`, and neither a
    # village nor a home village loot panel on the frame.
    world: World | None = None
    found: list[Detection] = Field(default_factory=list)


class FrameReading(BaseModel):
    """What the parsers a loop leans on make of one frame, for the `read` command.

    A screen the loop mishandled is almost always a screen it misread, and this
    is what says which of the readers disagreed with the eye. It is one model
    rather than a printout so a recorded run can be replayed through it.

    Not literally every function in `parsers/`, and the line is where a loop
    would ask: a reader some loop consults to decide what to do next belongs
    here, while one that only measures something the caller already found — the
    chat's own panel top — does not.
    That line moved once already, when the builder base's three screens turned
    out to be missing from a command the skills point a stuck night round at.
    """

    # Which village the frame was taken on, and the reason it leads: every other
    # field below is read against one of the two, and `stock` in particular
    # answers on both while meaning something different on each.
    world: World | None = None
    scout: ScoutView | None = None
    stock: VillageStock | None = None
    # The builder base's own two rows, which `stock` misreads: its gems bar
    # sits at the y the dark row is read from, so `stock` answers there with a
    # third number that is not a resource. Which of the two to believe is what
    # `world` says.
    builder_stock: VillageStock | None = None
    # What each bar's tooltip says it holds when full, which is empty on a frame
    # with no tooltip open — meaning every frame but the ones taken during a
    # ceiling read, since opening one takes a tap.
    capacity: StorageCapacity = StorageCapacity()
    army: tuple[int, int] | None = None
    # The wall menu as drawn beside the open build panel, which `confirm --pay` reads.
    panel_wall: PanelWallMenu | None = None
    bubbles: list[ResourceBubble] = Field(default_factory=list)
    builders: tuple[int, int] | None = None
    donatable: int = 0
    attack_menu: bool = False
    # The builder base's own three screens. They were missing while the skills
    # were already pointing a session at this command to debug a night round —
    # so a round reporting 畫面不在建築大師基地 could be asked every question
    # except the one that had actually failed. `attack_menu` above answers only
    # for the home village, because the two dialogs share nothing but the corner
    # the button that opens them sits in.
    night_menu: bool = False
    searching: bool = False
    loot_cart: bool = False
    # **The cart's sheet and the cart's button are two questions now**, and the
    # second one is the one a session comes here to ask: `loot_cart` says the
    # sheet is up, which it used to be able to say only when its 收集 was live.
    # Without this the frame that the trip gave up on — sheet open, button
    # greyed — answers every question except why it collected nothing.
    cart_ready: bool = False
    # The result screen, which is what ends a battle for every loop here —
    # `read_scout` answering None does not, and the two were confused once at
    # the cost of five rounds walking out of battles still being fought.
    battle_over: bool = False
    # A battle actually being fought, which `card_groups` was standing in for
    # and could not answer: the game's own panels carry a row of card-shaped
    # patches too, so this is the field that separates one from the other.
    in_battle: bool = False
    # The game's own yes/no panel, and both of its buttons. Which one to press
    # is never this reader's to say: 升級城牆 and 確定退出遊戲嗎 are the same
    # panel in the same pixels.
    dialog: GameDialog | None = None
    # Whether 下一個 is up, which `scout` cannot answer where it matters: it is
    # None both for 正在搜尋對手 and for an opponent whose loot will not read,
    # and this is what tells a run debugging the second one which it is looking at.
    skip_offered: bool = False
    # Whether the scout screen has finished fading in, which is the other thing
    # `scout` cannot say: it answers on a half-painted panel with numbers that
    # are wrong and a `can_skip` that reads like an expired countdown, and the
    # search loop refuses exactly those. Without this a frame the loop declined
    # is reported here as an ordinary reading with nothing marking it.
    panel_drawn: bool = False
    idle_dialog: bool = False
    # 首領，歡迎回來, the raid report whose 確定 used to read as 回營.
    welcome_back: bool = False
    # 正在載入, which every other reader answers None on; this is what says a
    # run that reported no village was in fact waiting on the server.
    loading: bool = False
    # The two settings pages the village export sits behind, and the row itself.
    # `export_row` is the coordinate `export` taps, so a run that reported it
    # could not find the row can be asked the same question about the frame it
    # kept — which is the whole reason a reader belongs in this command.
    settings_menu: bool = False
    more_settings: bool = False
    export_row: tuple[int, int] | None = None
    card_groups: list[list[int]] = Field(default_factory=list)
    counted: list[int] = Field(default_factory=list)
    # The same question at the builder base's own line, which the night loop
    # asks instead: its `1x` is too small to clear `counted`'s.
    night_counted: list[int] = Field(default_factory=list)
    freezes: list[int] = Field(default_factory=list)
    live: list[int] = Field(default_factory=list)
    on_field: list[int] = Field(default_factory=list)
    # Which cards the game is drawing selected. The builder base's second stage
    # opens with the surviving machine's card in that state, and a run that
    # could not read it was offered no ability for the whole stage — so this is
    # a reader whose being wrong has already cost a battle.
    selected: list[int] = Field(default_factory=list)
    counts: dict[int, int | None] = Field(default_factory=dict)
    # Where 確認 sits on the full-screen upgrade sheet, which is what every
    # building but a wall confirms through.
    upgrade_sheet: tuple[int, int] | None = None
    # What the game's own red line encloses, which is the one measurement behind
    # every coordinate a battle uses: a camera left somewhere else puts the whole
    # army where nobody asked for it, and this is what says so.
    village_box: tuple[int, int, int, int] | None = None


class GeminiTextPart(BaseModel):
    type: Literal["text"] = "text"
    text: str


class GeminiImagePart(BaseModel):
    type: Literal["image"] = "image"
    data: str
    mime_type: str = "image/png"


class GeminiResponseFormat(BaseModel):
    """Structured output: the JSON schema Gemini must answer with."""

    type: Literal["text"] = "text"
    mime_type: str = "application/json"
    json_schema: dict[str, Any] = Field(serialization_alias="schema")


class GeminiGenerationConfig(BaseModel):
    """How hard the model is asked to think before it answers."""

    thinking_level: ThinkingLevel


class GeminiRequest(BaseModel):
    """One `interactions.create` body, built here instead of as a loose dict."""

    model: str
    input: list[GeminiTextPart | GeminiImagePart]
    response_format: GeminiResponseFormat | None = None
    generation_config: GeminiGenerationConfig | None = None

    def body(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True, exclude_none=True)


class DecisionQuestion(BaseModel):
    """One yes/no question, which the Decisions API calls `noul`."""

    type: Literal["noul"] = "noul"
    instructions: str


class DecisionRequest(BaseModel):
    """One `decisions.create` body: an image and the questions asked of it."""

    model: str
    input: list[GeminiImagePart]
    questions: dict[str, DecisionQuestion]

    def body(self) -> dict[str, Any]:
        return self.model_dump()


class DecisionAnswer(BaseModel):
    """What the Decisions API made of one yes/no question.

    `probability` is the chance of yes and `confidence` the chance of the likelier
    answer, both None when the reply carried no answer. `seconds` is the call
    alone, `attempts` the HTTP requests behind it and `tokens` the input billed.
    """

    probability: float | None = None
    confidence: float | None = None
    seconds: float
    attempts: int
    tokens: int | None = None


YesNo = Literal["yes", "no"]
DecisionOutcome = Literal["answered", "unclear", "no_image", "no_key", "failed"]


class DecisionReport(BaseModel):
    """What `ai_coc decision` asked the Decisions API about one image, and what came back.

    A trial is tallied from these on the journal's `end` lines, so `sha256` and
    `size` name the image once its file is gone, and `model` the model that
    answered, which is what tells a line apart in every version (the `tier`
    some lines of 2026-11-19 carry is not written any more). `ground_truth` is
    the caller's own answer and `agrees` whether the two match, None unless
    both exist. `seconds` is the API call alone and `total_seconds` this
    process's life up to the report, the start-up an agent pays for the
    command included.
    """

    prompt: str
    image: Path
    sha256: str | None = None
    size: int | None = None
    model: str
    answer: YesNo | None = None
    probability: float | None = None
    confidence: float | None = None
    ground_truth: YesNo | None = None
    agrees: bool | None = None
    seconds: float | None = None
    total_seconds: float | None = None
    attempts: int | None = None
    tokens: int | None = None
    outcome: DecisionOutcome
