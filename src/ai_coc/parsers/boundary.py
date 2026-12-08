"""The red stroke the game draws around a village under attack, and the screen's fixed battle geometry.

The stroke bounds the ground the game refuses troops on, and no battle reads it
any more: coc-vision's field model reads that ground instead (`parsers.ground`,
#789). What is left here still needs the stroke or the fixed geometry:
`village_box`, which the camera settle measures against (#65), the stroke's
colour test, which the red-line lattice fit labels frames with for coc-vision
(`parsers.lattice`, `ai_coc lattice`), and `DEPLOY_BOUND`, the ground
`ai_coc bounds` measured a drop is taken on.
"""

from __future__ import annotations

import logging

from PIL import Image, ImageDraw, ImageChops
import numpy as np

from ai_coc.models import DEFAULT_MAP_CENTRE, MapFrame
from ai_coc.parsers.frame import open_frame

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

# Where the stroke is looked for. Below the playfield the card row starts, and
# a stroke found there is a card, not a boundary.
PLAYFIELD = (30, 105, 1570, 700)
# Four pieces of UI the game paints in its own red, which every reader here has
# to blank: the loot panel, our resource bars, 結束戰鬥 and 摧毀率.
UI_PANELS = ((0, 0, 320, 280), (1320, 0, 1600, 200), (0, 620, 230, 712), (1320, 600, 1600, 712))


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


def stroke_mask(rgb: np.ndarray) -> np.ndarray:
    """Which pixels of a whole (height, width, 3) frame pass the stroke's colour test."""
    rgb = rgb.astype(np.int16)
    red = rgb[..., 0]
    score = red - np.maximum(rgb[..., 1], rgb[..., 2])
    return (red >= STROKE_RED[0]) & (red <= STROKE_RED[1]) & (score >= STROKE_SCORE)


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


# The map's two directions on screen at the far zoom: an edge of the diamond
# climbs or falls this many pixels for every pixel across. Read off the stroke
# itself, whose straight runs fall into one bin of `y - slope * x` only at the
# right slope: the fullest bin held 483 px at 0.75 against 166 at 0.76 and 161
# at 0.74 (`tests/frames/battle_flat_reference.png`).
MAP_SLOPE = 0.75
