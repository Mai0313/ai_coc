"""Read the deployment boundary the game draws around a village under attack.

The red stroke is the game's own answer to the question the attack loop keeps
paying troops to guess: how far out a drop has to land before it is accepted. It
is drawn for the whole battle rather than only while a card is selected, so one
screenshot is enough, and it is UI painted over the scene rather than part of it,
so a village theme changes the ground under it but not the stroke itself.

What comes back is a reach along a ray rather than a polygon. The loop never
needs to know the shape: it needs a line to spread troops along, and the furthest
crossing in a given direction is exactly the point to drop just outside of.
"""

from __future__ import annotations

import math
import logging
import itertools

from PIL import Image, ImageDraw, ImageChops
import numpy as np

from ai_coc.models import DEFAULT_MAP_CENTRE, BaseGrid, MapFrame, GridCorner
from ai_coc.parsers.frame import SCREEN_SIZE, open_frame

logger = logging.getLogger(__name__)

# The middle of the battle map at the camera every battle opens on, and the one
# origin every other measurement here is taken from. Cast twelve rays out of it
# across an emptied village and the two clean opposite pairs came back 359/367
# and 361/359, so it is right to within a few pixels sideways; the vertical pair
# was 66 apart, which hints it belongs lower, but that was the home camera and
# one pair of rays is not enough to move a constant everything else is tuned to.
VILLAGE_CENTRE = DEFAULT_MAP_CENTRE

# The ground the game will accept a drop on, read off live frames rather than
# detected in them: the camera does not move between battles, and a village
# theme repaints the ground the edge runs along. It is wider than the 44x44 grid
# the buildings sit in (measured at 675 by 337 px from the middle) — and wider
# than this used to say. `ai_coc bounds` walked six rays inwards from the screen
# edge and the game took the very first probe on **every one of them**:
# (1570, 400), (30, 400), (1100, 700), (500, 700), (505, 105) and (1095, 105)
# all landed. The survey never found the map's edge, because the screen runs
# out first, so this is a lower bound rather than a measurement of the diamond.
# The grid widened by five tiles a side, which is where this started, would
# have clamped four of those six back inside.
#
# The diamond is kept rather than dropped for the screen corners, which no ray
# reaches: (30, 175) is still outside it, which is where a hero pushed out four
# times ended up and was lost.
DEPLOY_BOUND = MapFrame(centre=VILLAGE_CENTRE, half_width=1000, half_height=450)

# Measured on the stroke across four village themes: red sits between 130 and
# 215 while `red - max(green, blue)` runs 85 to 105, against -20 to -30 for the
# grass beside it. The upper red bound is what keeps the game's brighter oranges
# out — a wall highlight reads (255, 71, 0) and a fire (255, 140, 24), both of
# which clear the score but not the ceiling.
STROKE_RED = (125, 220)
STROKE_SCORE = 55

# Where a ray may look. Below the playfield the card row starts, and a stroke
# found there is a card, not a boundary.
PLAYFIELD = (30, 105, 1570, 700)
# Four pieces of UI the game paints in its own red, which every reader here has
# to blank: the loot panel, our resource bars, 結束戰鬥 and 摧毀率.
UI_PANELS = ((0, 0, 320, 280), (1320, 0, 1600, 200), (0, 620, 230, 712), (1320, 600, 1600, 712))
# The stroke is one to two pixels wide, so a ray steps a pixel at a time.
RAY_STEP = 1
# A ray crosses the stroke in a pixel or two and a wall in far more, which is
# what tells them apart once the colour test has let both through. It matters
# where the boundary lies outside the playfield: the ray then stops at the edge
# having never met it, and without this the last wall it grazed would be
# returned as the boundary and put the drop inside the village.
MAX_STROKE_RUN = 4
# A ray stops at the playfield edge, and where the boundary lies beyond that edge
# it never meets it — so whatever red it grazed on the way, a wall or a building's
# trim, becomes its answer. Measured across two live surveys of twelve rays each,
# a crossing that matched the game sat between 0.62 and 0.99 of the distance the
# ray was able to travel, while every reading that turned out to be inside the
# village sat at 0.45 or less. Half is the gap between them, and a ray under it
# reports nothing rather than something wrong.
MIN_REACH_RATIO = 0.5


# Where the village sits on screen, taken from the same red stroke, with the same
# UI panels blanked or they would drag the box out to the screen edge.
# The stroke is thin, so the profiles are taken over bands rather than whole
# columns: averaged over 600 rows a two-pixel crossing rounds away to nothing.
PROFILE_BANDS = 32
# What is left after the panels is a speckle of village trim, so the box is cut
# where this fraction of the stroke lies outside it rather than at its very last
# pixel. Measured over nine battles and both theme fixtures, that put the middle
# of the village within 35 px of the screen centre every time.
PROFILE_EDGE = 0.02
# A box far too small to be a village is a stray red button on a screen that has
# no boundary on it at all: the attack menu reads 217x67 that way. Measured, a
# real one spans 853 to 1166 across and 510 to 574 down.
MIN_VILLAGE_SPAN = (400, 250)


def _stroke(data: bytes, offset: int) -> bool:
    red, green, blue = data[offset], data[offset + 1], data[offset + 2]
    return STROKE_RED[0] <= red <= STROKE_RED[1] and red - max(green, blue) >= STROKE_SCORE


def stroke_mask(rgb: np.ndarray) -> np.ndarray:
    """`_stroke` over a whole (height, width, 3) frame at once, for readers that take every pixel."""
    rgb = rgb.astype(np.int16)
    red = rgb[..., 0]
    score = red - np.maximum(rgb[..., 1], rgb[..., 2])
    return (red >= STROKE_RED[0]) & (red <= STROKE_RED[1]) & (score >= STROKE_SCORE)


def _on_panel(x: int, y: int) -> bool:
    """Whether this point sits on a piece of UI the game paints in its own red."""
    return any(left <= x <= right and top <= y <= bottom for left, top, right, bottom in UI_PANELS)


def boundary_reach(
    png: bytes | Image.Image, degrees: float, centre: tuple[int, int] = VILLAGE_CENTRE
) -> tuple[int, int] | None:
    """The outermost point of the boundary along one ray, or None if it never crosses.

    Outermost rather than first: the stroke is a closed stair-step, so a ray
    leaving the middle can cross it several times where the village juts out.
    Only the last crossing bounds the ground the loop may drop on.

    Outermost is also why the UI has to be blanked here and not only in
    `village_box`: 結束戰鬥 and 摧毀率 are painted in the game's own red in the
    two corners a lower flank's rays run into, so they are the *last* thing a ray
    meets and they win. Measured on a recorded battle, the midpoint ray of the
    bottom-left flank answered (95, 665) — that is the 放棄 button, 753 px out,
    against a real boundary around 350 — and the bottom-right one answered
    (1556, 685). `fitted_line` threw both flanks away for having anchors at
    wildly different distances, which is the cheap way for this to go wrong; the
    expensive way is a fit that passes with the line's middle on a button.
    Swept over 24 recorded battle frames, the two together take the flanks that
    fit from 11 of 96 to 40.
    """
    image = png if isinstance(png, Image.Image) else open_frame(png)
    # Checked here as well as in `open_frame`, because this is the one reader
    # that also takes an image somebody else decoded.
    if image.size != SCREEN_SIZE:
        raise ValueError(f"邊界判讀只適用 1600x900，收到 {image.size[0]}x{image.size[1]}")
    # Raw bytes rather than a pixel accessor, the same way `parsers.scout` reads.
    data = image.tobytes()
    width = image.width
    left, top, right, bottom = PLAYFIELD
    dx = math.cos(math.radians(degrees))
    dy = math.sin(math.radians(degrees))
    furthest: tuple[int, int] | None = None
    reached = 0
    run: list[tuple[int, int]] = []
    for step in range(RAY_STEP, 1200, RAY_STEP):
        x = round(centre[0] + dx * step)
        y = round(centre[1] + dy * step)
        if not (left <= x <= right and top <= y <= bottom):
            break
        # A blanked step is not distance the ray was able to look through, so it
        # does not count towards what `MIN_REACH_RATIO` divides by either. Left
        # in, the ratio judges a real crossing against a stretch of ray nothing
        # could have been read on: the bottom-left flank's midpoint ray enters
        # 放棄 at 625 and runs to the playfield edge at 823, which turns a
        # boundary at 353 from 0.57 of what was readable into 0.43 of what was
        # walked. Blanking alone took the flanks that fit over 24 recorded
        # battle frames from 11 of 96 to 26; not counting the blanked steps
        # takes it to 40. Nothing is lost by skipping the rest of the step: all
        # four panels are anchored to a screen corner and the playfield edge
        # lies outside them, so a ray that enters one never leaves it again.
        if _on_panel(x, y):
            continue
        reached = step
        if _stroke(data, (y * width + x) * 3):
            run.append((x, y))
            continue
        if run and len(run) <= MAX_STROKE_RUN:
            furthest = run[-1]
        run = []
    if run and len(run) <= MAX_STROKE_RUN:
        furthest = run[-1]
    if furthest is None:
        return None
    radius = math.hypot(furthest[0] - centre[0], furthest[1] - centre[1])
    if radius < reached * MIN_REACH_RATIO:
        logger.debug(
            "Ray %.0f crossed at %.0f of %d travelled, too far in to be the boundary",
            degrees,
            radius,
            reached,
        )
        return None
    return furthest


def _trimmed(profile: list[int]) -> tuple[int, int] | None:
    """The span holding all but `PROFILE_EDGE` of a profile at each end."""
    total = sum(profile)
    if not total:
        return None
    cut = total * PROFILE_EDGE
    run = 0
    low = 0
    for index, value in enumerate(profile):
        run += value
        if run >= cut:
            low = index
            break
    run = 0
    high = len(profile) - 1
    for index in range(len(profile) - 1, -1, -1):
        run += profile[index]
        if run >= cut:
            high = index
            break
    return (low, high) if high > low else None


def _stroke_mask(image: Image.Image) -> Image.Image:
    """Every pixel in the stroke's red inside the playfield, the UI's own red blanked."""
    red, green, blue = image.split()
    score = ImageChops.subtract(red, ImageChops.lighter(green, blue))
    mask = ImageChops.multiply(
        score.point(lambda v: 255 if v >= STROKE_SCORE else 0),
        red.point(lambda v: 255 if STROKE_RED[0] <= v <= STROKE_RED[1] else 0),
    )
    blank = ImageDraw.Draw(mask)
    _left, top, _right, bottom = PLAYFIELD
    for box in ((0, 0, image.width, top), (0, bottom, image.width, image.height), *UI_PANELS):
        blank.rectangle(box, fill=0)
    return mask


def village_box(png: bytes) -> tuple[int, int, int, int] | None:
    """The screen rectangle the game's own red line encloses, or None if it will not read.

    Nothing downstream should assume where the camera is pointing: `push_out`
    moves a drop away from the screen centre, the preset flanks are screen
    coordinates and the spell grid is spaced off the middle. Reading the box was
    meant to catch a camera left anywhere else before it put the whole army in
    the wrong place.

    Known and open (#65): the box barely follows the camera, so it does not
    catch that yet. The mask is mostly village art that passes the red test,
    spread over the whole playfield, so the 2% trim lands near the playfield's
    edges wherever the camera points; the "within 35 px of the centre across
    nine battles" this used to cite is what a rectangle fixed to the screen
    reads too.
    """
    image = open_frame(png)
    mask = _stroke_mask(image)
    width, height = image.size
    bands = mask.resize((width, PROFILE_BANDS), Image.Resampling.BOX).tobytes()
    columns = [sum(bands[row * width + x] for row in range(PROFILE_BANDS)) for x in range(width)]
    strips = mask.resize((PROFILE_BANDS, height), Image.Resampling.BOX).tobytes()
    rows = [sum(strips[y * PROFILE_BANDS : (y + 1) * PROFILE_BANDS]) for y in range(height)]
    across, down = _trimmed(columns), _trimmed(rows)
    if across is None or down is None:
        return None
    if across[1] - across[0] < MIN_VILLAGE_SPAN[0] or down[1] - down[0] < MIN_VILLAGE_SPAN[1]:
        logger.info("Red found on %s but far too small to be a village", (across, down))
        return None
    return (across[0], down[0], across[1], down[1])


# A reading far short of what its neighbours found is a wall the ray grazed on
# its way out, not the boundary — the colour test alone cannot separate the two,
# because a wall's edge highlight is as thin as the stroke. The boundary is one
# closed curve, so the readings belong to it only if they sit near each other,
# and this is the fraction of the middle reading below which one is dropped.
# Known and open: rays on one flank of a diamond were measured as far apart as
# 304, 402 and 631, so this ratio also drops a correct reading. Dividing each by
# the radius the diamond would have there was tried and read worse: it let
# `boundary_reach`'s over-reads through, and lines landed further out than the
# presets. `boundary_reach` is the thing to fix first.
OUTLIER_RATIO = 0.6


def fitted_line(
    png: bytes,
    start: tuple[int, int],
    end: tuple[int, int],
    margin: int = 30,
    centre: tuple[int, int] = VILLAGE_CENTRE,
) -> tuple[tuple[int, int], ...] | None:
    """The same flank bent out to sit just outside this village's own red line.

    Three anchors rather than two, and that is the point: a village is a diamond,
    so a straight chord between two points on its boundary cuts back inside it
    across the middle. Fitting only the ends left every probe of the midpoint
    refused, which read as the whole flank being unusable — measured live, two
    flanks in a row were rejected at all five pushes that way before a third
    worked. The midpoint gets its own ray, so the line follows the village.

    None when any of the three rays never met the stroke, so the caller keeps the
    flank it had, and the troop passes push it out if it proves too close
    (`_spread_troops`, and `_spread_night` on the builder base).

    `centre` is where the village is sitting, which the attack loop moves when it
    drags a flank out from behind the card row.
    """
    image = open_frame(png)
    middle = ((start[0] + end[0]) // 2, (start[1] + end[1]) // 2)
    moved: list[tuple[int, int]] = []
    radii: list[float] = []
    for point in (start, middle, end):
        angle = math.degrees(math.atan2(point[1] - centre[1], point[0] - centre[0]))
        reach = boundary_reach(image, angle, centre)
        if reach is None:
            logger.info("No boundary on the ray through %s; keeping the preset flank", point)
            return None
        radii.append(math.hypot(reach[0] - centre[0], reach[1] - centre[1]))
        dx, dy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        moved.append((round(reach[0] + dx * margin), round(reach[1] + dy * margin)))
    # The boundary does not fold in on itself across one flank, so three anchors
    # at wildly different distances mean a ray matched a wall inside the village
    # rather than the stroke. `ai_coc probe`, which tests `boundary_reach` on
    # twelve rays, found it agreeing with the game on 7 in its first run and
    # reading inside the real boundary on four of the five misses, and an anchor
    # placed inside is the expensive direction to be wrong in: the line cuts
    # through the village and every probe on it is refused. Falling back here
    # costs only the preset flank the caller already had, which is what this ran
    # before it could read anything at all.
    if min(radii) < max(radii) * OUTLIER_RATIO:
        logger.info("Boundary radii %s disagree across the flank; keeping the preset", radii)
        return None
    logger.info("Flank %s-%s fitted to the boundary as %s", start, end, moved)
    return tuple(moved)


# The map's two directions on screen at the far zoom: an edge of the diamond
# climbs or falls this many pixels for every pixel across. Read off the stroke
# itself, whose straight runs fall into one bin of `y - slope * x` only at the
# right slope: the fullest bin held 483 px at 0.75 against 166 at 0.76 and 161
# at 0.74 (`tests/frames/battle_flat_reference.png`).
MAP_SLOPE = 0.75
# What tells the stroke from the rest of what passes its colour test, measured
# 2026-11-21 over 18 frames of eleven villages taken before the first drop: the
# two reference frames, `night_countdown.png`, and eight opponents of a farming
# run, four of them again after the camera drag. The stroke
# is at most three pixels tall, so a pixel with stroke red this far above or
# below it is a patch of scenery or of a building instead: a red pier on one
# scenery ran 47 to 49 px along an edge direction and put a corner 230 px out
# before this dropped it.
DIAMOND_THIN = 4
# A straight run is read through gaps this wide, which the stroke's stair-steps
# and its antialiasing leave, and counts as an edge of the outline from this
# many pixels across. Of the 72 outermost edges on those frames the shortest
# ran 51 px (the builder base reference's upper left); the longest run left
# outside a diamond was 45, a one-tile step of one village's outline 19 px
# further out, and nothing else outside ran past 34. A run that short moves an
# edge by a tile or two at most, which a grid to point with does not need.
DIAMOND_GAP = 3
DIAMOND_RUN = 46
# Two edges closer together than this are no village's outline: a battle well
# under way leaves a few red runs of spell and troop art, and they read as a
# sliver.
DIAMOND_SPAN = 120
# How far from a corner of the diamond the stroke may pass before the base no
# longer reaches that corner. The outline cuts its own corners, so on those
# frames a corner the base filled had stroke within 80 px of it, and the one
# corner of bare ground among them (the builder base reference's right) had
# none within 146; a third of a diamond's side is about 150 px.
CORNER_REACH = 100


def _edges(points: list[tuple[int, int]], sign: int) -> tuple[int, int] | None:
    """The outermost two straight runs of the stroke along one of the map's directions.

    Each is where its line meets the screen's left edge, `y - sign * slope * x`.
    A line at this slope rounds into two neighbouring bins, so they are read
    together and the fuller one names the line.
    """
    bins: dict[int, set[int]] = {}
    for x, y in points:
        bins.setdefault(round(y - sign * MAP_SLOPE * x), set()).add(x)
    edges: list[int] = []
    for line in sorted(bins):
        beside = bins.get(line + 1, set())
        across = sorted(bins[line] | beside)
        run = longest = 1
        for one, two in itertools.pairwise(across):
            run = run + two - one if two - one <= DIAMOND_GAP else 1
            longest = max(longest, run)
        if longest >= DIAMOND_RUN:
            edges.append(line if len(bins[line]) >= len(beside) else line + 1)
    return (edges[0], edges[-1]) if edges else None


def boundary_diamond(png: bytes) -> BaseGrid | None:
    """The diamond the red deployment line fits in, or None where no outline reads.

    The line follows the map's own two directions, so its bounding box along
    them is a diamond whose edges are the outermost straight run each way: the
    upper right and lower left edges fall to the right, the upper left and
    lower right ones to the left. The corners are where those measured edges
    cross, never picked by eye, since a corner is where the stroke is least
    straight. It is the frame to point at a village with, and it is only as
    square as the base: `empty` names the corners on screen
    the line stays away from. A corner can lie under the card row or off the
    screen, since the line does.

    For a frame taken before the first drop. Once troops are out the line
    shrinks with every building lost and spell art passes its colour test.
    """
    image = open_frame(png)
    data = _stroke_mask(image).tobytes()
    width = image.width
    lit: set[int] = set()
    at = data.find(255)
    while at >= 0:
        lit.add(at)
        at = data.find(255, at + 1)
    reach = DIAMOND_THIN * width
    left, top, right, bottom = PLAYFIELD
    thin = [
        (at % width, at // width)
        for at in lit
        if left <= at % width <= right and at - reach not in lit and at + reach not in lit
    ]
    falling, rising = _edges(thin, 1), _edges(thin, -1)
    if (
        falling is None
        or rising is None
        or min(falling[1] - falling[0], rising[1] - rising[0]) < DIAMOND_SPAN
    ):
        return None

    def meet(fall: int, rise: int) -> tuple[int, int]:
        return round((rise - fall) / (2 * MAP_SLOPE)), round((fall + rise) / 2)

    corners: dict[GridCorner, tuple[int, int]] = {
        "top": meet(falling[0], rising[0]),
        "right": meet(falling[0], rising[1]),
        "bottom": meet(falling[1], rising[1]),
        "left": meet(falling[1], rising[0]),
    }
    empty: list[GridCorner] = [
        name
        for name, (x, y) in corners.items()
        if left <= x <= right
        and top <= y <= bottom
        and not _on_panel(x, y)
        and not any(abs(px - x) <= CORNER_REACH and abs(py - y) <= CORNER_REACH for px, py in thin)
    ]
    logger.info("The deployment line fits in %s, empty at %s", corners, empty)
    return BaseGrid(**corners, empty=empty)
