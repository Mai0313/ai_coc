"""Fit the home village's tile lattice on a battle frame taken before the first drop.

The lines run along the map's two directions, `u = y - 0.75x` and
`v = y + 0.75x` (`boundary.MAP_SLOPE`), a period apart. The period differs from
battle to battle even though every round pinches out first: 19.10 to 20.89 px
over 47 recorded openings of 2026-11-24 to 11-30 (one tile 25.5 to 27.9 px
across), while six frames of one village with the camera dragged between them
agreed to 0.005 px. So nothing here is a constant of the screen; every frame is
fitted on its own, from two things it always carries:

- **The red deployment line runs on tile edges.** Its straight runs pile up at
  `u = phase + k * period` (and the same along `v`): on the 90 frames fitted,
  a median 91% of the run pixels lay within 1.5 px of a fitted line.
- **The lawn repeats once a tile.** Its checker, faint on most sceneries,
  correlates with the lattice only at the right period and phase, which is what
  tells apart the periods a red line of few runs fits equally well (two runs 927
  px apart are 45 tiles of 20.6 or 49 of 18.9).

Which line is line 0 comes last. A building keeps troops one tile off, so a
village built to the edge of the 44-tile square (lines 3 to 47) puts its outer
red runs on lines 2 and 48, never further out; where the runs span less, the
lawn's change across lines 3 and 47 decides. The 44-in-50 layout is the game's
(the default lawn's smooth checker starts on line 3 and ends on 47, and Wei's
dark floor's border runs along line 50); the game's own data states the slope
(0.7508 in `background_gamearea.sc`) but not the tile count.

A frame that leaves the period open names why (`LatticeGap`) rather than guess. The
builder base is not read: its tiles are smaller, its red zone a wash rather
than a stroke and its map another size.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING
import logging

from PIL import Image, ImageFilter
import numpy as np

from ai_coc.models import (
    MAP_TILES,
    BUILD_INSET,
    Lattice,
    LatticeFit,
    LatticeGap,
    LatticeAnchor,
    LatticePeriodBy,
    LatticeCandidate,
)
from ai_coc.parsers.frame import open_frame
from ai_coc.parsers.boundary import MAP_SLOPE, PLAYFIELD, UI_PANELS, stroke_mask

if TYPE_CHECKING:
    from collections.abc import Callable

    from ai_coc.models import TileSpan

logger = logging.getLogger(__name__)

# The red line's outermost runs lie this many tiles outside the buildable
# square: a building's no-deploy margin is one tile. A village built to the
# edge put its runs on lines 2 and 48 on 25 of 47 openings and on no frame
# further out.
RED_OUTSET = 1
RED_LOW = BUILD_INSET - RED_OUTSET
RED_SPAN = MAP_TILES - 2 * RED_LOW

# The stroke is one to two pixels wide, so it is redder than the ground four
# pixels around it; `boundary`'s colour test alone lets in red ground and roofs.
# 25 kept the line and dropped the sand of the red scenery on every recorded
# frame looked at.
STROKE_THIN = 25
# The stroke is drawn half transparent and takes the ground's colour: dull
# orange on green lawn, nearly nothing on sand. Where the colour test finds
# fewer run pixels than this along either direction, a looser test takes its
# place: red minus green this far above its 9x9 mean. 21 of 90 frames needed it.
STROKE_FALLBACK_BELOW = 300
STROKE_RELATIVE = 30
# A run pixel has stroke along the map's slope over this many px either side,
# at this fill: walls and roofs in the stroke's red are short or crooked.
RUN_HALF = 12
RUN_FILL = 0.8
# Too few run pixels either way to fit anything.
RUN_MIN = 60
# A village's red line spans at least this many tiles each way: the narrowest
# home battle fitted spanned 31, while the runs a frame that is not a battle
# offers span fewer (22 on `hud_day_build_panel.png`, whose panel hides half
# the village) and a builder base opening's spanned 0.
RED_SPAN_MIN = 26

# Where the period is looked for. The openings ran 19.10 to 20.89 and scout
# screens up to 21.85; the editor frame's 19.5 sits inside.
PERIOD_RANGE = (17.5, 23.5)
PERIOD_STEP = 0.01
# Comb peaks kept as candidates: within this share of the best, at most this many.
CANDIDATE_SHARE = 0.6
CANDIDATES = 8
# Among the candidates, those this close to the best comb are weighed further.
CLOSE_TO_BEST = 0.9
# A run pixel within this many px of its line counts as on it, and a line
# needs this many of them to count as a run.
ON_LINE = 1.5
RUN_PIXELS = 15
# A wrong period scatters the runs wider than the red line can lie (46 tiles),
# so the 46-tile window holding most of them leaves many out; the right one left
# out none on the frames fitted, scenery trim aside.
WINDOW_LOST = 0.15
# One period the red line fits clearly better than every other (the rest under
# `CLOSE_TO_BEST`) is taken where the lawn agrees at least this much: such home
# frames read 0.12 to 1.49, the two builder base openings the red line fitted
# alone 0.03.
ALONE_CHECKER = 0.10
# Among several periods the red line fits as well, the checker decides when its
# correlation reaches this and beats the next candidate by this ratio. Over the
# recorded frames the picks it made read 0.22 to 1.69 and led by 1.7 or more;
# the one wrong pick it made at 0.15 (the opening of 2026-11-26-010230, a plain
# diamond of a red line on a dark lawn) read 0.17.
CHECKER_MIN = 0.2
CHECKER_LEAD = 1.5
# The parts of a battle screen the game paints over the map, left out of the
# lawn's measures: the opponent's name and loot, our storages, the countdown,
# the boost and end buttons and 下一個. Wider than `UI_PANELS`, which only
# needs to blank the UI's own red.
HUD = (
    (0, 0, 480, 260),
    (1230, 0, 1600, 220),
    (680, 0, 920, 110),
    (0, 620, 760, 712),
    (1320, 570, 1600, 712),
)
# A smooth cell's median fine texture (luminance minus a 1.5 px blur) is under
# this: the default lawn's buildable square reads 2 to 5, the rough strip
# around it 8 and up.
SMOOTH = 6.0
# The lawn's measures leave this share of each cell's edge out, where the lines
# and their antialiasing sit.
CELL_INSET = 0.15


def _box_mean(a: np.ndarray, r: int) -> np.ndarray:
    """The mean over a (2r+1) square around every pixel, edges repeated."""
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (r + 1, r)
        c = np.cumsum(np.pad(a, pad, mode="edge"), axis=axis)
        n = a.shape[axis]
        a = (
            np.take(c, range(2 * r + 1, 2 * r + 1 + n), axis=axis)
            - np.take(c, range(n), axis=axis)
        ) / (2 * r + 1)
    return a


def _shift(m: np.ndarray, dx: int, dy: int) -> np.ndarray:
    """`m` read at (x + dx, y + dy), False off its edge."""
    out = np.zeros_like(m)
    h, w = m.shape
    out[max(0, -dy) : min(h, h - dy), max(0, -dx) : min(w, w - dx)] = m[
        max(0, dy) : min(h, h + dy), max(0, dx) : min(w, w + dx)
    ]
    return out


def _playfield(
    shape: tuple[int, int],
    panels: tuple[tuple[int, int, int, int], ...],
    field: tuple[int, int, int, int] = PLAYFIELD,
) -> np.ndarray:
    m = np.zeros(shape, dtype=bool)
    x0, y0, x1, y1 = field
    m[y0 : y1 + 1, x0 : x1 + 1] = True
    for x0, y0, x1, y1 in panels:
        m[y0 : y1 + 1, x0 : x1 + 1] = False
    return m


def _stroke(
    rgb: np.ndarray, *, loose: bool, field: tuple[int, int, int, int] = PLAYFIELD
) -> np.ndarray:
    a = rgb.astype(np.float32)
    if loose:
        rg = a[..., 0] - a[..., 1]
        m = (
            (rg - _box_mean(rg, 4) >= STROKE_RELATIVE)
            & (a[..., 0] > a[..., 1])
            & (a[..., 0] > a[..., 2])
        )
    else:
        score = a[..., 0] - np.maximum(a[..., 1], a[..., 2])
        m = stroke_mask(rgb) & (score - _box_mean(score, 4) >= STROKE_THIN)
    return m & _playfield(m.shape, UI_PANELS, field)


def _run_masks(m: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The stroke pixels on a straight run along `u` (an i line) and along `v` (a j line)."""
    thick = m | _shift(m, 0, 1) | _shift(m, 0, -1)
    out = []
    for sign in (1, -1):
        count = np.zeros(m.shape, dtype=np.int16)
        for k in range(-RUN_HALF, RUN_HALF + 1):
            count += _shift(thick, k, round(sign * MAP_SLOPE * k))
        out.append(m & (count >= RUN_FILL * (2 * RUN_HALF + 1)))
    return out[0], out[1]


def _runs(m: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The `u` of every stroke pixel on a run rising to the right and the `v` of every one on a run falling."""
    out = []
    for sign, mask in zip((1, -1), _run_masks(m), strict=True):
        ys, xs = np.nonzero(mask)
        out.append(ys - sign * MAP_SLOPE * xs)
    return out[0], out[1]


def _comb(c: np.ndarray, periods: np.ndarray, harmonics: int) -> np.ndarray:
    """How sharply `c` piles up at multiples of each period, 0 to 1."""
    first = np.exp(np.outer(-2j * np.pi / periods, c).astype(np.complex64))
    power, total = first, np.zeros(len(periods))
    for _ in range(harmonics):
        total += np.abs(power.mean(axis=1))
        power = power * first
    return total / harmonics


def _phase(c: np.ndarray, p: float) -> float:
    """Where `c` piles up modulo `p`: the fullest 0.7 px, refined by the mean of the pixels near it."""
    r = c % p
    bins = int(np.ceil(p / 0.1))
    h = np.bincount((r / 0.1).astype(int) % bins, minlength=bins).astype(float)
    peak = (
        np.argmax(np.convolve(np.concatenate([h[-3:], h, h[:3]]), np.ones(7), "valid")) + 0.5
    ) * 0.1
    near = np.abs((r - peak + p / 2) % p - p / 2) < ON_LINE
    return float(np.angle(np.mean(np.exp(2j * np.pi * c[near] / p))) / (2 * np.pi) * p) % p


def _lines(c: np.ndarray, p: float, ph: float) -> dict[int, int]:
    """Run pixels per line index, lines with fewer than `RUN_PIXELS` left out."""
    k = np.round((c - ph) / p).astype(int)
    ks, n = np.unique(k[np.abs(c - ph - k * p) < ON_LINE], return_counts=True)
    return {int(a): int(b) for a, b in zip(ks, n, strict=True) if b >= RUN_PIXELS}


def _window(lines: dict[int, int]) -> tuple[dict[int, int], float]:
    """The lines in the `RED_SPAN`-tile window holding most run pixels, and the share of them left outside."""
    start = max(
        range(min(lines), max(lines) + 1),
        key=lambda a: sum(n for k, n in lines.items() if a <= k <= a + RED_SPAN),
    )
    kept = {k: n for k, n in lines.items() if start <= k <= start + RED_SPAN}
    return kept, 1 - sum(kept.values()) / sum(lines.values())


class _Candidate:
    """One period the red line fits, with what it says about it."""

    def __init__(self, p: float, comb: float, u: np.ndarray, v: np.ndarray) -> None:
        self.p, self.comb = p, comb
        self.phu, self.phv = _phase(u, p), _phase(v, p)
        lines_u, lines_v = _lines(u, p, self.phu), _lines(v, p, self.phv)
        self.ok = bool(lines_u and lines_v)
        if self.ok:
            (self.lines_u, lost_u), (self.lines_v, lost_v) = _window(lines_u), _window(lines_v)
            self.lost = max(lost_u, lost_v)
            self.spans = (
                max(self.lines_u) - min(self.lines_u),
                max(self.lines_v) - min(self.lines_v),
            )
        # NaN until `_pick` weighs it, which it does only for those close to the best.
        self.checker = math.nan

    def lawn(self, hp: np.ndarray, ys: np.ndarray, xs: np.ndarray) -> float:
        """How strongly the lawn at (`ys`, `xs`) alternates cell by cell on this lattice."""
        u = (ys - MAP_SLOPE * xs - self.phu) / self.p
        v = (ys + MAP_SLOPE * xs - self.phv) / self.p
        return float(abs(np.mean(hp * np.sign(np.sin(np.pi * u) * np.sin(np.pi * v)))))


def _candidates(u: np.ndarray, v: np.ndarray) -> list[_Candidate]:
    periods = np.arange(*PERIOD_RANGE, PERIOD_STEP)
    s = _comb(u, periods, 3) + _comb(v, periods, 3)
    peaks = [
        k
        for k in range(1, len(s) - 1)
        if s[k] >= s[k - 1] and s[k] >= s[k + 1] and s[k] >= CANDIDATE_SHARE * s.max()
    ]
    found = []
    for k in sorted(peaks, key=lambda k: -s[k])[:CANDIDATES]:
        fine = np.arange(periods[k] - PERIOD_STEP, periods[k] + PERIOD_STEP, 0.0002)
        sf = _comb(u, fine, 6) + _comb(v, fine, 6)
        found.append(_Candidate(float(fine[np.argmax(sf)]), float(s[k]), u, v))
    return [c for c in found if c.ok]


def _pick(
    cands: list[_Candidate], checker: Callable[[_Candidate], float]
) -> tuple[_Candidate, LatticePeriodBy] | None:
    """The candidate the frame settles on, or None where it leaves the period open."""
    top = max(c.comb for c in cands)
    fit = [c for c in cands if c.comb >= CLOSE_TO_BEST * top and c.lost <= WINDOW_LOST]
    if not fit:
        return None
    for c in fit:
        c.checker = checker(c)
    if len(fit) == 1:
        return (fit[0], "alone") if fit[0].checker >= ALONE_CHECKER else None
    ranked = sorted(fit, key=lambda c: -c.checker)
    if ranked[0].checker >= CHECKER_MIN and ranked[0].checker >= CHECKER_LEAD * ranked[1].checker:
        return ranked[0], "checker"
    full = [c for c in fit if c.spans == (RED_SPAN, RED_SPAN) and c.lost == 0]
    if len(full) == 1:
        return full[0], "span"
    return None


def _smooth_cells(
    gray: Image.Image, mask: np.ndarray, lat: Lattice, low: int, high: int
) -> np.ndarray:
    """Whether each cell from line `low` to `high` reads as smooth lawn: 1, 0, or NaN where too little of it shows."""
    a = np.asarray(gray, dtype=np.float32)
    texture = np.abs(a - np.asarray(gray.filter(ImageFilter.GaussianBlur(1.5)), dtype=np.float32))
    ys, xs = np.nonzero(mask)
    i = (lat.u0 - (ys - MAP_SLOPE * xs)) / lat.period
    j = ((ys + MAP_SLOPE * xs) - lat.v0) / lat.period
    fi, fj = i % 1, j % 1
    inside = (fi > CELL_INSET) & (fi < 1 - CELL_INSET) & (fj > CELL_INSET) & (fj < 1 - CELL_INSET)
    ii, jj = np.floor(i[inside]).astype(int) - low, np.floor(j[inside]).astype(int) - low
    t = texture[ys[inside], xs[inside]]
    n = high - low
    keep = (ii >= 0) & (ii < n) & (jj >= 0) & (jj < n)
    key, t = ii[keep] * n + jj[keep], t[keep]
    order = np.lexsort((t, key))
    key, t = key[order], t[order]
    counts = np.bincount(key, minlength=n * n)
    starts = np.concatenate([[0], np.cumsum(counts)[:-1]])
    full = lat.tile_width * lat.period / 2 * (1 - 2 * CELL_INSET) ** 2
    smooth = np.full(n * n, np.nan)
    shown = counts > 0.6 * full
    smooth[shown] = t[starts[shown] + counts[shown] // 2] < SMOOTH
    return smooth.reshape(n, n)


# The bands of cells either side of the buildable square's edges, inside then
# outside: lines 3 to 6 against 0 to 3, and 44 to 47 against 47 to 50.
EDGE_BANDS = ((range(3, 6), range(3)), (range(44, 47), range(47, 50)))
# Cells along an edge counted, away from the corners.
EDGE_ALONG = range(5, 45)
# Fewest visible cells a band needs to count.
EDGE_CELLS = 6


def _band(
    sm: np.ndarray, low: int, rows: range, *, along_i: bool, shift: tuple[int, int]
) -> np.ndarray:
    """The visible cells of `rows` (in the shifted lattice's numbering) that `sm` holds."""
    cells = []
    for k in rows:
        for o in EDGE_ALONG:
            i, j = (k, o) if along_i else (o, k)
            bi, bj = i - shift[0] - low, j - shift[1] - low
            if 0 <= bi < sm.shape[0] and 0 <= bj < sm.shape[1]:
                cells.append(sm[bi, bj])
    found = np.array(cells)
    return found[~np.isnan(found)]


def _edge_step(sm: np.ndarray, low: int, shift: tuple[int, int]) -> float:
    """The mean step in the share of smooth cells across the four edges, either sign; 0 where none shows."""
    steps = []
    for along_i in (True, False):
        for inner, outer in EDGE_BANDS:
            cin = _band(sm, low, inner, along_i=along_i, shift=shift)
            cout = _band(sm, low, outer, along_i=along_i, shift=shift)
            if len(cin) >= EDGE_CELLS and len(cout) >= EDGE_CELLS:
                steps.append(cin.mean() - cout.mean())
    return abs(sum(steps)) / len(steps) if steps else 0.0


def _lawn_offsets(
    gray: Image.Image, mask: np.ndarray, base: Lattice, cand_i: list[int], cand_j: list[int]
) -> tuple[int, int]:
    """Which of the offsets the red line leaves puts the lawn's sharpest change on lines 3 and 47.

    Scored as the step in the share of smooth cells, either sign: some
    sceneries draw a rough strip around a smooth square, others a plain strip
    around a checker. `base` is numbered from the first offset of each.
    """
    # Every offset shifts the bands off `base` by up to one line fewer than its candidates.
    reach = max(len(cand_i), len(cand_j))
    low = -reach - 1
    sm = _smooth_cells(gray, mask, base, low, MAP_TILES + reach + 1)
    # u0 a line further raises every i by one; v0 a line further lowers every j.
    return max(
        ((oi, oj) for oi in cand_i for oj in cand_j),
        key=lambda o: _edge_step(sm, low, (o[0] - cand_i[0], cand_j[0] - o[1])),
    )


def _on_line(c: np.ndarray, p: float, ph: float) -> tuple[float, float]:
    """The share of run pixels within `ON_LINE` px of a line, and their RMS distance to it."""
    off = (c - ph + p / 2) % p - p / 2
    near = np.abs(off) < ON_LINE
    return float(near.mean()), float(np.sqrt(np.mean(off[near] ** 2)))


def read_lattice(png: bytes) -> Lattice | LatticeGap:
    """The tile lattice of a home village battle frame, or what kept the frame from settling it."""
    return fit_lattice(png).found


def fit_lattice(png: bytes) -> LatticeFit:
    """`read_lattice`'s answer with what the fit measured on the way, for whoever sets their own bar on it."""
    image = open_frame(png)
    rgb = np.asarray(image)
    u, v = _runs(_stroke(rgb, loose=False))
    loose = min(len(u), len(v)) < STROKE_FALLBACK_BELOW
    if loose:
        u, v = _runs(_stroke(rgb, loose=True))
    fit = LatticeFit(found="little_line", loose=loose, run_pixels=(len(u), len(v)))
    if min(len(u), len(v)) < RUN_MIN:
        logger.info("Lattice: too little straight red line (%d and %d px)", len(u), len(v))
        return fit
    cands = _candidates(u, v)
    if not cands:
        logger.info("Lattice: the red line fits no period")
        fit.found = "no_period"
        return fit
    green = image.getchannel("G")
    hp = np.clip(
        np.asarray(green, dtype=np.float32)
        - np.asarray(green.filter(ImageFilter.GaussianBlur(8)), dtype=np.float32),
        -30,
        30,
    )
    lawn = _playfield(hp.shape, HUD)
    ys, xs = np.nonzero(lawn)
    w = hp[ys, xs] - hp[ys, xs].mean()
    picked = _pick(cands, lambda c: c.lawn(w, ys, xs))
    fit.candidates = [
        LatticeCandidate(
            period=c.p,
            comb=c.comb,
            lost=c.lost,
            spans=c.spans,
            checker=None if math.isnan(c.checker) else c.checker,
        )
        for c in cands
    ]
    if picked is None:
        logger.info(
            "Lattice: the period is left open, candidates %s",
            ", ".join(f"{c.p:.2f} (checker {c.checker:.2f})" for c in cands),
        )
        fit.found = "open_period"
        return fit
    c, why = picked
    (on_u, rms_u), (on_v, rms_v) = _on_line(u, c.p, c.phu), _on_line(v, c.p, c.phv)
    fit.on_line, fit.residual = (on_u, on_v), (rms_u, rms_v)
    if min(c.spans) < RED_SPAN_MIN:
        logger.info("Lattice: the red runs span only %s tiles, too few for a village", c.spans)
        fit.found = "short_line"
        return fit
    # i = (u0 - u) / p: the largest-u run is the bottom-left one, which has the
    # smallest i; j = (v - v0) / p, so the smallest-v run is the top-left one.
    # Every run has to land on lines 2 to 48.
    cand_i = list(range(max(c.lines_u) + RED_LOW, min(c.lines_u) + MAP_TILES - RED_LOW + 1))
    cand_j = list(range(max(c.lines_v) - (MAP_TILES - RED_LOW), min(c.lines_v) - RED_LOW + 1))
    anchor_i: LatticeAnchor = "red_line" if len(cand_i) == 1 else "lawn_edge"
    anchor_j: LatticeAnchor = "red_line" if len(cand_j) == 1 else "lawn_edge"
    fit.offsets = (len(cand_i), len(cand_j))
    ki, kj = cand_i[0], cand_j[0]
    if len(cand_i) > 1 or len(cand_j) > 1:
        base = Lattice(
            period=c.p, u0=c.phu + ki * c.p, v0=c.phv + kj * c.p, period_by=why,
            anchor_i=anchor_i, anchor_j=anchor_j, red_i=(0, 0), red_j=(0, 0),
        )  # fmt: skip
        ki, kj = _lawn_offsets(image.convert("L"), lawn, base, cand_i, cand_j)
    lattice = Lattice(
        period=c.p,
        u0=c.phu + ki * c.p,
        v0=c.phv + kj * c.p,
        period_by=why,
        anchor_i=anchor_i,
        anchor_j=anchor_j,
        red_i=(ki - max(c.lines_u), ki - min(c.lines_u)),
        red_j=(min(c.lines_v) - kj, max(c.lines_v) - kj),
    )
    logger.info(
        "Lattice: %.3f px a line (%s), line 0 by %s and %s, red runs on lines %s and %s",
        lattice.period, why, anchor_i, anchor_j, lattice.red_i, lattice.red_j,
    )  # fmt: skip
    fit.found = lattice
    return fit


# Where a side's red line is looked for: the whole screen above the card row,
# the UI's own red blanked. The playfield's top (y 105) is the ray search's
# range, and the red line near the map's top corner runs above it.
SIDE_FIELD = (0, 0, 1599, PLAYFIELD[3])


def outermost_red(png: bytes, lattice: Lattice, span: TileSpan) -> int | None:
    """The red line's outermost line along a stretch of one side, as tiles in from that edge; None where none shows.

    Read off the stroke's straight runs whose tile falls on the stretch, so a
    red roof inside the village counts for nothing: only the outermost matters.
    Red beyond the map's edge is scenery and left out. Red between the edge and
    the line only moves the answer outwards, which is still ground a drop is
    taken on.
    """
    rgb = np.asarray(open_frame(png))
    low, high = sorted((span.start, span.end))
    for loose in (False, True):
        ys, xs = np.nonzero(
            np.logical_or(*_run_masks(_stroke(rgb, loose=loose, field=SIDE_FIELD)))
        )
        i = (lattice.u0 - (ys - MAP_SLOPE * xs)) / lattice.period
        j = ((ys + MAP_SLOPE * xs) - lattice.v0) / lattice.period
        depth, along = {
            "A": (j, i),
            "B": (MAP_TILES - i, j),
            "C": (i, j),
            "D": (MAP_TILES - j, i),
        }[span.side]
        on = (along >= low) & (along <= high) & (depth >= 0)
        if on.sum() >= RUN_PIXELS:
            return round(float(depth[on].min()))
    logger.info("Lattice: no red line along side %s from %s to %s", span.side, low, high)
    return None
