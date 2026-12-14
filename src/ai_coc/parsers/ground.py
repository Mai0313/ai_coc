"""Read a battlefield off coc-vision's field models: this battle's tile lattice, and the ground the game refuses troops on.

Each village has its model (`adapters.ground`), which answers on a grid a
quarter of the frame's size, for every cell, how sure it is that the cell lies
on the map (the home village's 50-tile `playable`, the builder base's 34-tile
`inner_ground`, the whole diamond, drawn on behind the HUD as well) and that
the game refuses a troop there (`no_deploy`: buildings and walls with their
one-tile margin, which is the ground inside the red line). Both are
probabilities, and a cell at 0.5 or more counts.

The lattice is fitted to the map's diamond the way coc-vision fits it
(`field_geometry.fit_lattice_from_mask`, where its accuracy was measured): each
of the four edges is placed where the probability crosses 0.5, from the cells
whose gradient faces that edge, and the square is solved from three or four of
them. coc-vision then nudges the square to overlap the probabilities better;
over 393 recorded home openings that moved no corner more than 1.7 px and
changed no frame's outcome, so it is left out. The lines run along
`u = y - 0.75x` and `v = y + 0.75x`, as `Lattice` says.

The same refused ground gives `ai_coc draw` its pointing grid (`base_grid`)
and `ai_coc probe` the line it tests against the game (`refused_reach`), both
on the home village alone.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING
import logging

import numpy as np

from ai_coc.models import MAP_TILES, NIGHT_TILES, World, Lattice, BaseGrid, LatticeFit, side_tile
from ai_coc.parsers.boundary import PLAYFIELD, UI_PANELS

if TYPE_CHECKING:
    from ai_coc.models import TileSpan, GridCorner

logger = logging.getLogger(__name__)

# The frame the model's grid covers.
SCREEN = (1600, 900)
MAP_SLOPE = 0.75
# Where a cell counts as on the map, or as refused.
SURE = 0.5
# The four edges of the map: the direction the map's probability rises across
# each (inward, as a unit vector on screen) and whether it is a line of `u`
# (i 50 and i 0) or of `v` (j 0 and j 50).
EDGES = (
    ("u_min", -0.6, 0.8, True),
    ("u_max", 0.6, -0.8, True),
    ("v_min", 0.6, 0.8, False),
    ("v_max", -0.6, -0.8, False),
)
# A cell takes part in placing an edge when its gradient is at least this steep
# (per grid cell) and faces the edge at least this squarely, and an edge needs
# this many such cells. coc-vision's values.
EDGE_GRADIENT = 0.12
EDGE_FACING = 0.55
EDGE_CELLS = 6
# Placements further than this many grid cells from their median are dropped
# before the mean, so a stray patch of map off the diamond moves nothing.
EDGE_SPREAD = 1.25
# The overlap reads every third cell each way, as coc-vision's does at this size.
OVERLAP_STRIDE = 3

# A lattice off the battle's zoom, or one whose diamond overlaps the map's
# probabilities poorly, is not this battle's; the home village plays on the
# reference camera instead (`plans.on_screen`), the builder base its preset
# flank. Home, measured 2026-12-09 on 389 recorded openings (the dataset's 342
# and 47 `opening.png`): every one fitted, period 18.3 to 20.9 px, overlap
# 0.937 to 0.999, within 1.7 px of the lattice coc-vision's own fit gives; two
# builder base openings fed to it overlapped 0.84 and 0.87. Builder base,
# measured 2026-12-14 with `field_night_v1` on the 681 night openings the
# dataset kept from 12-03 to 12-12 and 5 `opening.png`: every one showed all
# four edges, period 23.1 to 25.5 px at the far zoom and 31.3 to 34.7 px on
# 167 frames of 12-03, 12-07 and 12-08 that opened closer (Stage 1 and 2
# alike, none since), and both fit the map, so both are taken; overlap 0.903
# to 0.986, but for one frame kept mid-battle on 12-08, fitted wrong at 0.879.
PERIOD_RANGES: dict[World, tuple[float, float]] = {"day": (17.5, 23.5), "night": (22.5, 35.5)}
MIN_IOU = 0.9

# The bottom of the screen the model does not read: the card row from y 727,
# and the battle's buttons above it (結束戰鬥, the two boosts, 下一個), which it
# leaves out of `no_deploy` while they are drawn.
CARD_ROW_TOP = 727
HUD_BUTTONS = (
    (21, 638, 208, 704),
    (224, 638, 474, 704),
    (496, 638, 747, 704),
    (1327, 580, 1589, 702),
)
# What the builder base's opening draws over its map, which the night model
# reads as refused: the defender's and the attacker's name plates, the
# countdown (離戰鬥開始剩下), 結束戰鬥 and the 軍隊已強化 plate. Measured
# 2026-12-14 on the 686 night openings above: the countdown sits over the map's
# top corner, and read as refused ground it put 585 troop lines along the whole
# top-left edge on its outermost tile; masked, the edge's refused ground starts
# a median 2 tiles in, and no refused ground outside the map is left that is
# not a building's margin.
NIGHT_HUD = (
    (0, 0, 340, 105),
    (690, 0, 910, 105),
    (1390, 0, 1600, 105),
    (21, 590, 208, 665),
    (225, 590, 475, 665),
)
HUDS: dict[World, tuple[tuple[int, int, int, int], ...]] = {"day": HUD_BUTTONS, "night": NIGHT_HUD}
# How finely the refused ground is walked: along a stretch, and inward from
# the map's edge, as far as the map's middle.
TILE_SAMPLE = 0.25
# A corner of the pointing grid is bare ground (`BaseGrid.empty`) when no
# refused ground reads within this many tiles of it, along both of the map's
# directions. Measured 2026-12-09 against the red line's own diamond on the 287
# day openings of 2026-12-01 to 12-08 it read on: at 8 the two named the same
# corners bare on 573 of the 579 that lay on the playfield, at 6 on 554, and
# at 10 on 575 with four bare corners missed.
CORNER_TILES = 8


def _cell_centres(shape: tuple[int, int]) -> tuple[np.ndarray, np.ndarray, float, float]:
    """The screen x of every column's middle and y of every row's, and the px a cell spans each way."""
    h, w = shape
    sx, sy = SCREEN[0] / w, SCREEN[1] / h
    return (np.arange(w) + 0.5) * sx, (np.arange(h) + 0.5) * sy, sx, sy


def _robust_mean(values: np.ndarray, weights: np.ndarray, spread: float) -> float:
    """The weighted mean of the values within `spread` of their median."""
    median = float(np.median(values))
    keep = np.abs(values - median) <= spread
    if not keep.any():
        return median
    return float(np.average(values[keep], weights=weights[keep]))


def _edge(
    prob: np.ndarray,
    rows: np.ndarray,
    cols: np.ndarray,
    edge: tuple[str, float, float, bool],
    facing: np.ndarray,
) -> float:
    """One edge's `u` or `v`, from the 0.5 crossings next to these cells, else from their gradient."""
    _, nx, ny, along_u = edge
    _, _, sx, sy = _cell_centres(prob.shape)
    dc, dr = (1 if nx > 0 else -1), (1 if ny > 0 else -1)
    p0, pv, ph = prob[rows, cols], prob[rows + dr, cols], prob[rows, cols + dc]
    cross_v = (p0 < SURE) & (pv >= SURE) & (pv > p0)
    cross_h = (p0 < SURE) & (ph >= SURE) & (ph > p0)
    crossed = cross_v | cross_h
    if crossed.any():
        r, c, p = rows[crossed], cols[crossed], p0[crossed]
        cv, ch = cross_v[crossed], cross_h[crossed]
        total, count = np.zeros(len(r)), np.zeros(len(r))
        tv = (SURE - p[cv]) / (pv[crossed][cv] - p[cv])
        xv, yv = (c[cv] + 0.5) * sx, (r[cv] + 0.5 + tv * dr) * sy
        total[cv] += yv - MAP_SLOPE * xv if along_u else yv + MAP_SLOPE * xv
        count[cv] += 1
        th = (SURE - p[ch]) / (ph[crossed][ch] - p[ch])
        xh, yh = (c[ch] + 0.5 + th * dc) * sx, (r[ch] + 0.5) * sy
        total[ch] += yh - MAP_SLOPE * xh if along_u else yh + MAP_SLOPE * xh
        count[ch] += 1
        coord, weights = total / count, facing[crossed]
    else:
        delta = np.clip((SURE - p0) / facing, -max(sx, sy), max(sx, sy))
        x, y = (cols + 0.5) * sx + delta * nx, (rows + 0.5) * sy + delta * ny
        coord, weights = (y - MAP_SLOPE * x if along_u else y + MAP_SLOPE * x), facing
    return _robust_mean(coord, weights, max(sx, sy) * EDGE_SPREAD)


def _edges(prob: np.ndarray) -> dict[str, float]:
    """The map's edges the probabilities show, each as its `u` or `v`; an edge off the frame is left out."""
    _, _, sx, sy = _cell_centres(prob.shape)
    gx_cell = 0.5 * (prob[2:-2, 3:-1] - prob[2:-2, 1:-3])
    gy_cell = 0.5 * (prob[3:-1, 2:-2] - prob[1:-3, 2:-2])
    gx, gy = gx_cell / sx, gy_cell / sy
    steep = np.hypot(gx_cell, gy_cell) > EDGE_GRADIENT
    rows, cols = np.nonzero(steep)
    gx, gy = gx[rows, cols], gy[rows, cols]
    norm = np.hypot(gx, gy)
    found: dict[str, float] = {}
    for edge in EDGES:
        _, nx, ny, _ = edge
        facing = gx * nx + gy * ny
        picked = facing / norm >= EDGE_FACING
        if picked.sum() >= EDGE_CELLS:
            found[edge[0]] = _edge(prob, rows[picked] + 2, cols[picked] + 2, edge, facing[picked])
    return found


def _square(edges: dict[str, float], world: World) -> Lattice | None:
    """The village's map square three or four edges make, a whole pair of them at least."""
    has_u, has_v = {"u_min", "u_max"} <= edges.keys(), {"v_min", "v_max"} <= edges.keys()
    if len(edges) < 3 or not (has_u or has_v):
        return None
    tiles = MAP_TILES if world == "day" else NIGHT_TILES
    if has_u and has_v:
        period = ((edges["u_max"] - edges["u_min"]) + (edges["v_max"] - edges["v_min"])) / (
            2 * tiles
        )
        u0 = (edges["u_max"] + edges["u_min"] + tiles * period) / 2
        v0 = (edges["v_min"] + edges["v_max"] - tiles * period) / 2
    elif has_u:
        period = (edges["u_max"] - edges["u_min"]) / tiles
        u0 = edges["u_max"]
        v0 = edges.get("v_min", edges.get("v_max", 0.0) - tiles * period)
    else:
        period = (edges["v_max"] - edges["v_min"]) / tiles
        v0 = edges["v_min"]
        u0 = edges.get("u_max", edges.get("u_min", 0.0) + tiles * period)
    return Lattice(period=period, u0=u0, v0=v0, world=world) if period > 0 else None


def _overlap(lattice: Lattice, prob: np.ndarray) -> float:
    """How well the lattice's map diamond overlaps the map's probabilities: their soft intersection over union."""
    xs, ys, _, _ = _cell_centres(prob.shape)
    cells = prob[::OVERLAP_STRIDE, ::OVERLAP_STRIDE]
    xs, ys = xs[::OVERLAP_STRIDE][None, :], ys[::OVERLAP_STRIDE][:, None]
    u, v = ys - MAP_SLOPE * xs, ys + MAP_SLOPE * xs
    inside = (
        (u <= lattice.u0)
        & (u >= lattice.u0 - lattice.tiles * lattice.period)
        & (v >= lattice.v0)
        & (v <= lattice.v0 + lattice.tiles * lattice.period)
    )
    shared = float(cells[inside].sum())
    union = float(cells.sum()) + float(inside.sum()) - shared
    return shared / union if union else 0.0


def fit_lattice(on_map: np.ndarray, world: World = "day") -> LatticeFit:
    """This battle's tile lattice of `world`'s map off the model's map probabilities, or why they gave none."""
    edges = _edges(on_map)
    lattice = _square(edges, world)
    if lattice is None:
        logger.info("Lattice: the map shows %d of its four edges, too few", len(edges))
        return LatticeFit(found="no_edges", edges=len(edges))
    iou = _overlap(lattice, on_map)
    fit = LatticeFit(found=lattice, edges=len(edges), iou=round(iou, 4))
    low, high = PERIOD_RANGES[world]
    if not low <= lattice.period <= high:
        logger.info("Lattice: %.2f px a line is off the far zoom", lattice.period)
        fit.found = "off_scale"
    elif iou < MIN_IOU:
        logger.info("Lattice: the fitted map overlaps the model's by only %.3f", iou)
        fit.found = "poor_fit"
    else:
        logger.info(
            "Lattice: %.3f px a line, u0 %.1f, v0 %.1f, off %d edges, overlap %.3f",
            lattice.period, lattice.u0, lattice.v0, len(edges), iou,
        )  # fmt: skip
    return fit


def _readable(x: np.ndarray, y: np.ndarray, world: World = "day") -> np.ndarray:
    """Which of these screen points `world`'s model can read: on the frame, above the card row and off its HUD."""
    read = (x >= 0) & (x < SCREEN[0]) & (y >= 0) & (y < CARD_ROW_TOP)
    for left, top, right, bottom in HUDS[world]:
        read &= ~((x >= left) & (x <= right) & (y >= top) & (y <= bottom))
    return read


def _refused(
    no_deploy: np.ndarray, x: np.ndarray, y: np.ndarray, world: World = "day"
) -> np.ndarray:
    """Which of these screen points the model reads as refused ground; one it cannot read (off the frame, the card row, the HUD) is not."""
    h, w = no_deploy.shape
    read = _readable(x, y, world)
    col, row = np.floor(x * w / SCREEN[0]).astype(int), np.floor(y * h / SCREEN[1]).astype(int)
    refused = np.zeros(read.shape, dtype=bool)
    refused[read] = no_deploy[row[read], col[read]] >= SURE
    return refused


def refused_depth(no_deploy: np.ndarray, lattice: Lattice, span: TileSpan) -> float | None:
    """The outermost refused ground along a stretch of one map edge, as tiles in from that edge; None where none reads.

    Each point of the stretch is walked inward to the map's middle and its first
    refused cell taken; the stretch answers the outermost of them. A point the
    model cannot read (off the frame, the card row, the HUD) is walked past, so
    a stretch partly hidden can only answer deeper than the truth there, never
    shallower.
    """
    low, high = sorted((span.start, span.end))
    depths = np.arange(0, lattice.tiles / 2 + TILE_SAMPLE / 2, TILE_SAMPLE)
    depth, along = np.meshgrid(depths, np.arange(low, high + TILE_SAMPLE / 2, TILE_SAMPLE))
    # `side_tile` and `Lattice.at` are plain arithmetic, so they take the whole grid at once.
    i, j = side_tile(span.side, depth, along, lattice.tiles)  # ty: ignore[invalid-argument-type]
    x, y = (np.asarray(one) for one in lattice.at(i, j))
    refused = _refused(no_deploy, x, y, lattice.world)
    hit = refused.any(axis=1)
    if not hit.any():
        return None
    return float(depths[refused.argmax(axis=1)[hit]].min())


def base_grid(no_deploy: np.ndarray, lattice: Lattice) -> BaseGrid | None:
    """The diamond this battle's refused ground fits in on its lattice, which `ai_coc draw` points with; None where none reads on the map.

    It is the refused ground's extent along the lattice's i and j, so its edges
    run along the map's own two directions and it follows the base, not the
    map: a base that is not square leaves ground inside it, and `empty` names
    the corners on the playfield with no refused ground near them. A corner
    can lie off the screen or under the card row, placed by the ground that
    shows along its two edges.
    """
    xs, ys, _, _ = _cell_centres(no_deploy.shape)
    x, y = np.meshgrid(xs, ys)
    hit = _refused(no_deploy, x, y)
    x, y = x[hit], y[hit]
    i = (lattice.u0 - (y - MAP_SLOPE * x)) / lattice.period
    j = ((y + MAP_SLOPE * x) - lattice.v0) / lattice.period
    on = (i >= 0) & (i <= MAP_TILES) & (j >= 0) & (j <= MAP_TILES)
    i, j = i[on], j[on]
    if not len(i):
        return None
    tiles: dict[GridCorner, tuple[float, float]] = {
        "top": (i.max(), j.min()),
        "right": (i.max(), j.max()),
        "bottom": (i.min(), j.max()),
        "left": (i.min(), j.min()),
    }
    corners = {name: lattice.at(*tile) for name, tile in tiles.items()}
    left, top, right, bottom = PLAYFIELD
    empty: list[GridCorner] = [
        name
        for name, (ci, cj) in tiles.items()
        if left <= corners[name][0] <= right
        and top <= corners[name][1] <= bottom
        and not any(
            a <= corners[name][0] <= c and b <= corners[name][1] <= d for a, b, c, d in UI_PANELS
        )
        and not (np.maximum(np.abs(i - ci), np.abs(j - cj)) <= CORNER_TILES).any()
    ]
    logger.info("The refused ground fits in %s, empty at %s", corners, empty)
    return BaseGrid(
        **{name: (round(px), round(py)) for name, (px, py) in corners.items()}, empty=empty
    )


def refused_reach(
    no_deploy: np.ndarray, degrees: float, centre: tuple[int, int]
) -> tuple[int, int] | None:
    """The outermost refused ground the model reads along one ray out of `centre`, or None where the ray meets none or its end is out of sight.

    Outermost because the base has gaps in it: only the last refused ground on
    a ray bounds the ground a drop is taken on. Refused ground that runs on off
    the frame, under the card row or behind a button ends somewhere the model
    cannot see, so that ray answers nothing rather than the edge of the view.
    """
    step = np.arange(1, math.hypot(*SCREEN))
    x = centre[0] + step * math.cos(math.radians(degrees))
    y = centre[1] + step * math.sin(math.radians(degrees))
    refused = _refused(no_deploy, x, y)
    if not refused.any():
        return None
    last = int(np.nonzero(refused)[0][-1])
    if last + 1 == len(step) or not _readable(x[last + 1 : last + 2], y[last + 1 : last + 2])[0]:
        return None
    return round(float(x[last])), round(float(y[last]))
