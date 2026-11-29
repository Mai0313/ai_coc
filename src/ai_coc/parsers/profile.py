"""The profile window's 我的個人資料 tab: whether it is up on 家鄉, and the unit cards it lists.

The lower part of the tab lists the village's units as grids of square tiles in two columns that scroll together: 英雄, 戰寵 and 守衛 on the left, 部隊, 法術 and 攻城機器 on the right, each under a header of its own. Every tile carries its unit's default portrait (no hero skins), in colour whether maxed or not, and grey while locked, which is why the tab is the reference set for a card detector.

Where a section sits depends on how far the tab is scrolled, so nothing here knows a section's place: the tile rows are found as rows that differ from their panel's colour, and a section is a run of them with clean margins above and below. Which section is which is the caller's, from their order in the scroll (`commands.cards`).

Measured on the two frames the user and the session that drove them checked tile by tile on 2026-11-29, one after one swipe and one at the bottom (`tests/frames/profile_cards_*.png`).
"""

from __future__ import annotations

import io
from typing import TYPE_CHECKING
import itertools
import statistics

from PIL import Image, ImageStat, ImageChops

from ai_coc.models import (
    Hall,
    CardUnit,
    CardPanel,
    GameTable,
    CardColumn,
    GameEntity,
    CardSection,
    GameEntities,
    CardCertainty,
    VillageExport,
)

from .frame import open_frame
from .glyphs import signature, ink_patches
from .settings import window_open

if TYPE_CHECKING:
    from collections.abc import Sequence

# The selected tab is drawn in cream and the others in brown: the patch left of
# 我的個人資料's label measures 1.0 cream selected and 0.0 otherwise, on the
# profile, settings and more-settings pages alike.
PROFILE_TAB = (272, 78)
PROFILE_TAB_BOX = (186, 45, 208, 112)
PROFILE_TAB_CREAM = 0.8

# The 家鄉 / 建築大師基地 / 部落首都 buttons under the tabs: the selected one is
# lighter, (193, 191, 176) against (144, 136, 127), so 家鄉 is read against its
# neighbour rather than against a colour. The window keeps whichever tab and
# button were last open (`status` leaves it on 設定), so both are pressed.
HOME_TAB = (393, 163)
HOME_TAB_BOX = (262, 140, 360, 184)
BUILDER_TAB_BOX = (680, 140, 730, 184)
TAB_LIGHTER = 25

# The rows the tab's content scrolls through: below the buttons' bar, above the
# window's bottom edge.
VIEW = (212, 857)
# Each column's panel, as (where the strip its background is read from starts,
# where the tiles' search starts, where it ends). The strip lies inside the
# panel left of every tile, so each row's background is its own panel's colour
# there, which the gradient lighting the top of the tab changes row by row.
COLUMNS: dict[CardColumn, tuple[int, int, int]] = {
    "left": (191, 195, 645),
    "right": (672, 675, 1410),
}

# The cut the user checked tile by tile on 2026-11-29 (`_cut`). Every tile is
# 64x64 in every section; the column pitch is fractional (about 70.7 on the
# right and 73.4 on the left), so it is fitted per section.
SIZE = 64
# Summed RGB distance from the background that counts as drawn. 40 keeps the
# grey locked tiles, which 60 loses; the gap between two panels is 39 off the
# panels' colour, so it stays background.
BG_DIFF = 40
# A column belongs to a tile when this share of its band differs.
COL_FILL = 0.35
# A row band starts where this share of the section's width differs.
ROW_FILL = 0.15
# A tile's top is the first row where this share of its width differs.
TOP_FILL = 0.8
# No run of rows or columns shorter than this is a tile.
RUN = 40
# How far above a section's first row and below its last the box `_cut` reads
# reaches, as the boxes the checked cut was made from did. The background is
# the box's median, which sits near the line between two reds on 法術, so the
# margins are what gives the same 93 tiles: every pair from (12, 11) to
# (17, 19) does on both frames, 法術 moving a pixel at (12, 10); these sit in
# the middle.
BOX_ABOVE = 14
BOX_BELOW = 14
# Finding the sections, a row of tiles is where at least half a tile's width
# differs from that row's own background; a header's text reaches that on some
# rows, but never for `RUN`.
ROW_INK = SIZE // 2
# Two rows of one section are at most this far apart (13 between 部隊's rows,
# 3 between 法術's); what follows a section's last row, the next header or the
# picture closing the tab, starts 21 or more below it.
ROW_GAP = 16
# The tab ends on a picture across both columns, which stands 158 rows tall at
# the foot of each at the bottom of the scroll; a row of cards the view cuts
# there is at most 72.
END_ROWS = 100

# The level badge in a tile's bottom left, relative to the tile's corner: its
# digits stand 10 px tall from 43 to 46 below the tile's top, starting 3 px in
# on a maxed (gold) badge and 7 px in on a black one. The box's top row is
# above every digit and its bottom row below, so a light patch reaching either
# is the portrait or the gold badge's pale top edge, not a digit.
BADGE_BOX = (0, 40, 34, 59)
# The digits are white with a black outline; their thinnest strokes come out
# about 150 on every channel.
BADGE_INK = 150
BADGE_GREY = 80
# A digit is drawn 10 rows tall and 3 (the 1) to 8 columns wide. Left of the
# digits, the badge's pale rim (a gold badge's) or the tile's light border
# (beside a black one) stands one or two columns wide, or curls into a patch 16
# rows tall (the Apprentice Warden's gold badge, live on 2026-11-29).
BADGE_ROWS = 8
BADGE_TALLEST = 12
BADGE_LINE = 2
BADGE_WIDEST = 9
# The 1 stands on a foot that reaches under the next digit and touches it; the
# two come apart at the first column past the 1's stem with no ink on the
# middle rows.
BADGE_MIDDLE = (5, 9)
# A maxed unit's badge is gold, a black one's black. The strip under a gold
# badge's digits holds 27 to 65 gold pixels and under a black one's 0 or 1, on
# every tile of 2026-11-29. A black badge starts 5 px into the tile, and the
# portrait's light patches left of it are no digit; a gold badge starts 2 px in.
GOLD_BOX = (4, 56, 24, 60)
GOLD_PIXELS = 10
BLACK_START = 6
# Digits of one number stand one or two columns apart; no level has more than three.
BADGE_SPACING = 2
BADGE_DIGITS_MAX = 3
# The first digit starts within this far of the tile's left edge: a lone digit
# stands in the middle of its badge, 13 px in.
BADGE_START = 16
# The badge's digits, as `glyphs.signature` normalises them, learnt from the 91
# unlocked tiles of 2026-11-29 against the levels the export gave them. A digit
# has more than one where it comes out differently beside a touching 1 or on a
# gold badge. Every sample lay within 12 bits of its own digit's nearest and 20
# or more from any other digit's, and the tolerance sits between.
BADGE_DIGITS = (
    (
        "0",
        0b01111111101111001111111100111111100011111110001111111000111111100011111110001111111000111111100011111110001111111111111011111111000111111100,
    ),
    (
        "0",
        0b00111111100011111111011100111101100001111110000111111000011111100001111110000111111000011111100001110110000111011111111000111111000011111100,
    ),
    (
        "1",
        0b11111110001111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111110001111000,
    ),
    (
        "1",
        0b00011111111111111111111111111100011111110001111111000111111100011111110001111111000111111100011111110001111111000111111100011111110001111111,
    ),
    (
        "2",
        0b01111111111111100111111100011111100001111110000111110000011100000011110011111000111110000011110000001110000000111111111111111111111111111111,
    ),
    (
        "2",
        0b00111111100011101111001100011100110000110011000011000000011100000111100001111100000111000000111000001111000000111111111111111111110011111111,
    ),
    (
        "3",
        0b01111111101111001111111100111111100011110000001110000000111000001111100000001110110000011111100001111110001111111101111011110111000011111100,
    ),
    (
        "3",
        0b00001100001111111111111111111111100001111110000111000000111100011111100001111110000000111111100001111110000111111100111111111111110111111110,
    ),
    (
        "3",
        0b11111111111110000111111000011111100001110000000111000000011100011111100000001111100000011111000001111110000111111100111111111111110111111000,
    ),
    (
        "3",
        0b00001100000011111100011111111011110011111100001111000000111000001111100000111110000000111011000011111110001111111111111011111111000111111100,
    ),
    (
        "4",
        0b00111111100011111110001111111000111011100111001110011100111011110011101110001110111001111111110111111111111111000001111100000111110000001110,
    ),
    (
        "4",
        0b00011111100001111110001111111000110011100011001110001100011001100001100110000110111100111011111111100111111111000001111000000011000000000100,
    ),
    (
        "5",
        0b11111111101111111110111111111011110000001111000000111100000011111111100000001111000000111100000011111110000111111100111011110011100111111110,
    ),
    (
        "6",
        0b01111111101111001110111100111011100011101110000000111000000011111111001111111110111000011111100001111110000111111101111011110111000011111100,
    ),
    (
        "7",
        0b11111111111111111111111111111100000111110000011110000001110000000111000001111100000111100000011110000001111000001111100000111100000011100000,
    ),
    (
        "8",
        0b01111111101110001111111000111111100001111111001111111100111101111111100111001110111000011111100001111110000111111100111111110011110111111110,
    ),
    (
        "8",
        0b00001100001111111100111111111011100011111110000111111100111101111111100111111110011100111011100001111110000111111000011111110011110111111110,
    ),
    (
        "8",
        0b01111111100111001110011000011001100001100110000110001100110000111111000111111110011100111001100001101110000111011000011001110011000111111100,
    ),
    (
        "9",
        0b00001100000011111100011111111011110011111110000111111000111111111111111111111111000111111100000001111100000111011000011000110011000011111100,
    ),
)
BADGE_TOLERANCE = 15

# A locked tile is pure grey: inside its border the mean spread between its
# channels measured 0.0 on both locked tiles of 2026-11-29, and 26.4 or more on
# the 91 unlocked ones.
LOCKED_SPREAD = 8

# What unlocks each section's units, in the order the tab lists them: a
# section's units go by the first hall that trains them, then by the level that
# hall unlocks them at (the barracks' troops, then the dark barracks', then the
# squad barracks'). The tab lists 部隊 in that order, not by data_id: the giant,
# unlocked at barracks 3, comes before the goblin at 4. The guardians have no
# such hall and go in data_id order. Measured against the export and the tables
# of 2026-11-29 on every tile, the locked troop and spell included.
UNLOCKS: dict[CardSection, tuple[GameTable, tuple[Hall, ...]]] = {
    "heroes": ("heroes", ("hero_hall",)),
    "units": ("characters", ("barracks", "dark_barracks", "squad_barracks")),
    "pets": ("pets", ("pet_house",)),
    "spells": ("spells", ("spell_factory", "dark_spell_factory")),
    "guardians": ("guardians", ()),
    "siege_machines": ("characters", ("siege_workshop",)),
}
# What lining a card up with a unit costs when their levels disagree, when a
# card is left with no unit, and when a unit the village has is left with no
# card. A locked unit left out costs less: the tab need not show every one.
MISMATCH = 1.0
NO_UNIT = 1.0
NO_CARD = 1.0
LOCKED_UNSHOWN = 0.5

# How far apart two frames may be lined up, and how close a line-up must be.
# The content moves rigidly, so the right shift matches to the pixel; a frame
# with the animated banner at the bottom stays within 2 grey levels.
MIN_OVERLAP = 80
SHIFT_MATCH = 4.0
SHIFT_BOX = (190, VIEW[0], 1416, VIEW[1])

Box = tuple[int, int, int, int]


def _pixels(image: Image.Image) -> list[tuple[int, int, int]]:
    data = image.tobytes()
    return [(data[i], data[i + 1], data[i + 2]) for i in range(0, len(data), 3)]


def profile_open(png: bytes) -> bool:
    """Whether the profile window is up with 我的個人資料 selected."""
    pixels = _pixels(open_frame(png).crop(PROFILE_TAB_BOX))
    cream = sum(min(p) > 190 and max(p) - min(p) < 30 for p in pixels) / len(pixels)
    return window_open(png) and cream >= PROFILE_TAB_CREAM


def home_open(png: bytes) -> bool:
    """Whether the 我的個人資料 tab is up showing 家鄉, rather than the builder base or the capital."""
    if not profile_open(png):
        return False
    image = open_frame(png)
    home, builder = (
        sum(ImageStat.Stat(image.crop(box)).mean) / 3 for box in (HOME_TAB_BOX, BUILDER_TAB_BOX)
    )
    return home - builder >= TAB_LIGHTER


def _far(image: Image.Image, column: CardColumn) -> tuple[bytes, int, int]:
    """One column's view as a mask of what differs from each row's background: its bytes, width and height."""
    strip, left, right = COLUMNS[column]
    top, bottom = VIEW
    crop = image.crop((left, top, right, bottom))
    background = (
        image
        .crop((strip, top, left, bottom))
        .resize((1, bottom - top), Image.Resampling.BOX)
        .resize(crop.size, Image.Resampling.NEAREST)
    )
    red, green, blue = ImageChops.difference(crop, background).split()
    total = ImageChops.add(ImageChops.add(red, green), blue)
    return total.point(lambda value: 255 if value > BG_DIFF else 0).tobytes(), *crop.size


def _runs(values: Sequence[bool], least: int = 1) -> list[tuple[int, int]]:
    """Each stretch of True at least `least` long, as (start, end)."""
    found: list[tuple[int, int]] = []
    start: int | None = None
    for i, value in enumerate([*values, False]):
        if value and start is None:
            start = i
        elif not value and start is not None:
            if i - start >= least:
                found.append((start, i))
            start = None
    return found


def _columns(mask: bytes, width: int, top: int, bottom: int) -> list[int]:
    """How many rows of a band differ in each column."""
    band = mask[top * width : bottom * width]
    return [band[x::width].count(255) for x in range(width)]


def _median(histogram: list[int], total: int) -> float:
    """The median of one channel's values, from its histogram."""

    def nth(n: int) -> int:
        seen = 0
        for value, count in enumerate(histogram):
            seen += count
            if seen > n:
                return value
        return 255

    return (nth((total - 1) // 2) + nth(total // 2)) / 2


def _distant(crop: Image.Image) -> bytes:
    """A mask of what differs from the box's background, its median colour, by more than `BG_DIFF` summed over the channels.

    Each channel's distance is taken doubled, which keeps a median between two
    values exact, and capped, which changes no answer against the doubled line.
    """
    total = crop.width * crop.height
    histogram = crop.histogram()
    red, green, blue = (
        band.point([min(255, round(2 * abs(v - middle))) for v in range(256)])
        for band, middle in zip(
            crop.split(),
            (_median(histogram[c * 256 : (c + 1) * 256], total) for c in range(3)),
            strict=True,
        )
    )
    summed = ImageChops.add(ImageChops.add(red, green), blue)
    return summed.point(lambda value: 255 if value > 2 * BG_DIFF else 0).tobytes()


def _cut(image: Image.Image, box: Box) -> list[Box]:
    """One section's tiles as 64x64 boxes on screen, row by row, from a box around its rows.

    The cut the user checked tile by tile on 2026-11-29, as it was written
    then. The columns are a grid fitted to the section, since tiles that touch
    run together and the first run of a row can start early: the left edges of
    runs one tile wide give the pitch, taken over each row's widest span so
    rounding does not accumulate, and every tile is placed on that grid. A row
    of tiles is where `ROW_FILL` of the box's width differs.
    """
    x0, y0, _, _ = box
    crop = image.crop(box)
    width, height = crop.size
    mask = _distant(crop)
    bands = _runs(
        [mask[y * width : (y + 1) * width].count(255) / width > ROW_FILL for y in range(height)],
        RUN,
    )
    singles = [
        [
            start
            for start, end in _runs(
                [count / (b - t) > COL_FILL for count in _columns(mask, width, t, b)], RUN
            )
            if SIZE - 6 <= end - start < SIZE + 6
        ]
        for t, b in bands
    ]
    lefts = sorted(x for row in singles for x in row)
    if not lefts:
        return []
    steps = [b - a for a, b in itertools.pairwise(lefts) if RUN < b - a < 2 * SIZE]
    rough = statistics.median(steps) if steps else 72
    spans = [
        (row[-1] - row[0]) / round((row[-1] - row[0]) / rough)
        for row in singles
        if len(row) > 1 and round((row[-1] - row[0]) / rough)
    ]
    pitch = statistics.median(spans) if spans else rough
    grid = statistics.median([x - round((x - lefts[0]) / pitch) * pitch for x in lefts])
    rows: list[tuple[int, list[float]]] = []
    for t, b in bands:
        slots: set[int] = set()
        for start, end in _runs(
            [count / (b - t) > COL_FILL for count in _columns(mask, width, t, b)], RUN
        ):
            first = round((start - grid) / pitch)
            slots.update(range(first, max(first, round((end - SIZE - grid) / pitch)) + 1))
        tiles = [grid + k * pitch for k in sorted(slots)]

        def top_of(left: float, t: int = t, b: int = b) -> int:
            x = round(left)
            for y in range(t, b):
                row = mask[y * width : (y + 1) * width][x : x + SIZE]
                if row and row.count(255) / len(row) > TOP_FILL:
                    return y
            return t

        rows.append((int(statistics.median([top_of(x) for x in tiles])), tiles))
    # The rows share one pitch; a first row whose top a header strip fooled is put back on it.
    if len(rows) >= 3:
        pitch_y = statistics.median([b[0] - a[0] for a, b in itertools.pairwise(rows[1:])])
        if abs((rows[1][0] - rows[0][0]) - pitch_y) > 3:
            rows[0] = (int(rows[1][0] - pitch_y), rows[0][1])
    return [
        (x0 + round(x), y0 + top, x0 + round(x) + SIZE, y0 + top + SIZE)
        for top, xs in rows
        for x in xs
    ]


def card_panels(png: bytes) -> list[CardPanel]:
    """Every section showing on a frame of the tab, top to bottom in each column, with its tiles where it shows whole.

    A section is a run of tile rows; it shows whole when the view reaches far
    enough past its first and last rows that another of its rows would show,
    and nothing cut by the view's edge stands there. A whole one carries its
    tiles in screen coordinates; one cut by the view carries none, but still
    says where it is, so the caller can count the sections in their order.
    """
    image = open_frame(png)
    panels: list[CardPanel] = []
    for column, (_, left, right) in COLUMNS.items():
        mask, width, height = _far(image, column)
        runs = _rows(mask, width, height)
        cut = [start == 0 or end == height for start, end in runs]
        tiles = [
            i
            for i, (start, end) in enumerate(runs)
            if not cut[i] and RUN <= end - start <= SIZE + 16
        ]
        groups: list[list[int]] = []
        for i in tiles:
            # Measured from the last row of tiles, since a part-filled row's
            # top border can stand as a run of its own just above it.
            if groups and runs[i][0] - runs[groups[-1][-1]][1] <= ROW_GAP:
                groups[-1].append(i)
            else:
                groups.append([i])
        for group in groups:
            first, last = runs[group[0]], runs[group[-1]]
            above = (
                group[0] > 0 and first[0] - runs[group[0] - 1][1] <= ROW_GAP and cut[group[0] - 1]
            )
            below = (
                group[-1] + 1 < len(runs)
                and runs[group[-1] + 1][0] - last[1] <= ROW_GAP
                and cut[group[-1] + 1]
            )
            whole = first[0] > ROW_GAP and height - last[1] > ROW_GAP and not above and not below
            top, bottom = VIEW[0] + first[0], VIEW[0] + last[1]
            panels.append(
                CardPanel(
                    column=column,
                    top=top,
                    bottom=bottom,
                    whole=whole,
                    boxes=_cut(image, (left, top - BOX_ABOVE, right, bottom + BOX_BELOW))
                    if whole
                    else [],
                )
            )
    return panels


def _rows(mask: bytes, width: int, height: int) -> list[tuple[int, int]]:
    """Each run of rows where a column's view has something drawn across at least `ROW_INK` of it."""
    return _runs([mask[y * width : (y + 1) * width].count(255) >= ROW_INK for y in range(height)])


def scrolled_to_end(png: bytes) -> bool:
    """Whether a frame shows the bottom of the tab: the picture closing it standing at the foot of both columns.

    A swipe that moves nothing says so only together with this, since the
    game can also ignore a swipe.
    """
    image = open_frame(png)
    for column in COLUMNS:
        mask, width, height = _far(image, column)
        runs = _rows(mask, width, height)
        if not runs or runs[-1][1] != height or runs[-1][1] - runs[-1][0] < END_ROWS:
            return False
    return True


def scroll_shift(before: bytes, after: bytes) -> int | None:
    """How far the tab's content moved up between two frames, or None where no shift lines them up."""
    first, second = (open_frame(png).convert("L").crop(SHIFT_BOX) for png in (before, after))
    width, height = first.size

    def apart(shift: int) -> float:
        upper = first.crop((0, shift, width, height))
        lower = second.crop((0, 0, width, height - shift))
        return ImageStat.Stat(ImageChops.difference(upper, lower)).mean[0]

    best = min(range(height - MIN_OVERLAP + 1), key=apart)
    return best if apart(best) <= SHIFT_MATCH else None


def read_cards(png: bytes, boxes: list[Box]) -> list[tuple[bool, int | None]]:
    """Each tile as whether it is locked and the level its badge reads, None where it does not."""
    image = open_frame(png)
    return [(_locked(image, box), _level(image, box)) for box in boxes]


def card_pictures(png: bytes, boxes: list[Box]) -> list[bytes]:
    """Each tile cut out of the frame as a PNG of its own."""
    image = open_frame(png)
    pictures: list[bytes] = []
    for box in boxes:
        picture = io.BytesIO()
        image.crop(box).save(picture, "PNG")
        pictures.append(picture.getvalue())
    return pictures


def _locked(image: Image.Image, box: Box) -> bool:
    """Whether a tile is drawn grey, which is how the tab shows a unit not unlocked yet."""
    x0, y0, x1, y1 = box
    spread = [max(p) - min(p) for p in _pixels(image.crop((x0 + 6, y0 + 6, x1 - 6, y1 - 6)))]
    return sum(spread) / len(spread) < LOCKED_SPREAD


def _level(image: Image.Image, box: Box) -> int | None:
    digits = ""
    for pattern in badge_glyphs(image, box):
        if pattern is None:
            return None
        digit, template = min(BADGE_DIGITS, key=lambda known: (known[1] ^ pattern).bit_count())
        if (template ^ pattern).bit_count() > BADGE_TOLERANCE:
            return None
        digits += digit
    return int(digits) if digits else None


def badge_glyphs(image: Image.Image, box: Box) -> list[int | None]:
    """Each glyph of the number on a tile's badge as a bit pattern, left to right; empty where none starts at the badge's place.

    The digits are the badge's patches of white tall enough to be one, the
    narrow pale lines left of them and anything reaching above or below a
    digit's rows left out, a 1 touching the next digit cut from it, and the
    run of them that starts at the badge's place. A glyph too short to be a
    digit comes back None.
    """
    x0, y0, _, _ = box
    left, top, right, bottom = GOLD_BOX
    gold = sum(
        r >= 180 and b <= 110 and r - b >= 90
        for r, _, b in _pixels(image.crop((x0 + left, y0 + top, x0 + right, y0 + bottom)))
    )
    left, top, right, bottom = BADGE_BOX
    band = image.crop((x0 + left, y0 + top, x0 + right, y0 + bottom))
    pixels = _pixels(band)
    width, height = band.size
    mask = [
        [
            min(p) >= BADGE_INK and max(p) - min(p) < BADGE_GREY
            for p in pixels[y * width : (y + 1) * width]
        ]
        for y in range(height)
    ]
    glyphs: list[list[tuple[int, int]]] = []
    for cells in ink_patches(mask):
        rows = {y for y, _ in cells}
        if 0 in rows or height - 1 in rows or not BADGE_ROWS <= len(rows) <= BADGE_TALLEST:
            continue
        glyphs.extend(_apart(_trimmed(cells)))
    start = 0 if gold >= GOLD_PIXELS else BLACK_START
    glyphs = sorted(
        (cells for cells in glyphs if BADGE_LINE < _width(cells) <= BADGE_WIDEST),
        key=lambda cells: min(x for _, x in cells),
    )
    glyphs = [cells for cells in glyphs if min(x for _, x in cells) >= start]
    if not glyphs or min(x for _, x in glyphs[0]) > BADGE_START:
        return []
    number = [glyphs[0]]
    for cells in glyphs[1:BADGE_DIGITS_MAX]:
        if min(x for _, x in cells) - max(x for _, x in number[-1]) - 1 > BADGE_SPACING:
            break
        number.append(cells)
    patterns: list[int | None] = []
    for cells in number:
        own = [[False] * width for _ in range(height)]
        for y, x in cells:
            own[y][x] = True
        xs = [x for _, x in cells]
        patterns.append(signature(own, min(xs), max(xs) + 1, BADGE_ROWS))
    return patterns


def _trimmed(cells: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """A patch without a lone pixel of antialiasing standing on its top or bottom row."""
    rows = [y for y, _ in cells]
    for edge in (min(rows), max(rows)):
        if rows.count(edge) == 1:
            cells = [cell for cell in cells if cell[0] != edge]
    return cells


def _width(cells: list[tuple[int, int]]) -> int:
    xs = [x for _, x in cells]
    return max(xs) - min(xs) + 1


def _apart(cells: list[tuple[int, int]]) -> list[list[tuple[int, int]]]:
    """A patch of badge ink as the digits it holds: a 1 whose foot touches the next digit is cut from it."""
    if _width(cells) <= BADGE_WIDEST:
        return [cells]
    top, bottom = BADGE_MIDDLE
    left = min(x for _, x in cells)
    middle = {x for y, x in cells if top <= y < bottom}
    cut = next(
        (x for x in range(left + BADGE_LINE + 1, left + BADGE_WIDEST) if x not in middle), None
    )
    if cut is None:
        return [cells]
    return [[cell for cell in cells if cell[1] < cut], [cell for cell in cells if cell[1] >= cut]]


def _unlocked_by(entity: GameEntity, halls: tuple[Hall, ...]) -> tuple[int, int, int] | None:
    """Where a unit goes in its section's order: which of the halls unlocks it, at what level, and its data_id."""
    needs = entity.levels[0].needs if entity.levels else {}
    for rank, hall in enumerate(halls):
        if hall in needs:
            return rank, needs[hall], entity.data_id
    return None


def card_units(
    section: CardSection, export: VillageExport | None, tables: GameEntities | None
) -> list[CardUnit]:
    """The units a section of the tab lists, in its order, each with its level in the village or None while locked.

    They are every home village unit of the section's table that one of its
    halls unlocks, so super troops, event troops and the troops that only
    appear inside others are left out as the tab leaves them out. Of units
    sharing a name, the village's own is kept and the rest dropped: the pets
    table lists a second Phoenix and event copies of three others. With no
    tables, or for the guardians, it is the village's own in data_id order.
    """
    owned = {row.data: row for row in (export.day.get(section, []) if export else [])}
    table, halls = UNLOCKS[section]
    if tables is None or not halls:
        return [
            CardUnit(data_id=row.data, zh=row.zh, en=row.en, level=row.lvl)
            for row in sorted(owned.values(), key=lambda row: row.data)
        ]
    order = {
        entity.data_id: key
        for entity in tables.entities
        if entity.world == "day"
        and entity.table == table
        and (key := _unlocked_by(entity, halls)) is not None
    }
    by_id = {entity.data_id: entity for entity in tables.entities}
    names = {by_id[data_id].en for data_id in owned if data_id in order}
    units: list[CardUnit] = []
    for data_id in sorted(order, key=order.__getitem__):
        entity, row = by_id[data_id], owned.get(data_id)
        if row is None:
            if entity.en in names:
                continue
            names.add(entity.en)
        units.append(
            CardUnit(
                data_id=data_id, zh=entity.zh, en=entity.en, level=None if row is None else row.lvl
            )
        )
    return units


def name_cards(
    cards: list[tuple[bool, int | None]], units: list[CardUnit]
) -> list[tuple[CardUnit | None, CardCertainty]]:
    """Line a section's cards, each (locked, level read), up with its units in order, and say how sure each name is.

    The cheapest alignment wins: a card costs nothing on a unit whose level its
    badge reads, or locked on a locked unit, and `MISMATCH` on any other unit;
    a card with no unit costs `NO_UNIT`, a unit with no card `NO_CARD`, or
    `LOCKED_UNSHOWN` while locked. So a card the export does not have yet, or
    a unit it lists that the tab leaves out, shifts the names around it no
    further than it has to, and only a card that cost nothing is `certain`.
    """

    def apart(card: tuple[bool, int | None], unit: CardUnit) -> float:
        locked, level = card
        fits = unit.level is None if locked else unit.level is not None and unit.level == level
        return 0.0 if fits else MISMATCH

    rows, cols = len(cards), len(units)
    cost = [[0.0] * (cols + 1) for _ in range(rows + 1)]
    for i in range(1, rows + 1):
        cost[i][0] = cost[i - 1][0] + NO_UNIT
    for j in range(1, cols + 1):
        cost[0][j] = cost[0][j - 1] + (LOCKED_UNSHOWN if units[j - 1].level is None else NO_CARD)
    for i in range(1, rows + 1):
        for j in range(1, cols + 1):
            skipped = LOCKED_UNSHOWN if units[j - 1].level is None else NO_CARD
            cost[i][j] = min(
                cost[i - 1][j - 1] + apart(cards[i - 1], units[j - 1]),
                cost[i - 1][j] + NO_UNIT,
                cost[i][j - 1] + skipped,
            )
    named: list[tuple[CardUnit | None, CardCertainty]] = []
    i, j = rows, cols
    while i > 0:
        if j > 0 and cost[i][j] == cost[i - 1][j - 1] + apart(cards[i - 1], units[j - 1]):
            fits = apart(cards[i - 1], units[j - 1]) == 0 and not cards[i - 1][0]
            named.append((units[j - 1], "certain" if fits else "unsure"))
            i, j = i - 1, j - 1
        elif cost[i][j] == cost[i - 1][j] + NO_UNIT:
            named.append((None, "unknown"))
            i -= 1
        else:
            j -= 1
    return named[::-1]
