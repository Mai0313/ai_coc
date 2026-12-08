"""The home village tile lattice the field model fits: on a battle frame, `ai_coc draw --only lattice` and `ai_coc lattice`.

The two whole battle screens committed are the frames the lattice is pinned on: `battle_flat_reference.png`, whose 44-tile square the hub session checked against the lawn's edge on 2026-11-30, and `battle_red_scenery.png`, a village built to the edge whose red line sits on lines 2 and 48 both ways.
"""

from __future__ import annotations

import io
import sys
import json
from typing import get_args
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops
import pytest

from ai_coc import cli, commands
from ai_coc.models import Lattice, FrameLog, LatticeGap, DrawOptions, LatticeFrameOutcome
from ai_coc.drawing import CARD_ROW_TOP, draw_lattice
from ai_coc.parsers.frame import open_frame
from ai_coc.parsers.ground import MIN_IOU
from ai_coc.adapters.ground import fit_field

FRAMES = Path(__file__).parent / "frames"
DAY = (FRAMES / "battle_flat_reference.png").read_bytes()
RED = (FRAMES / "battle_red_scenery.png").read_bytes()

# How far a corner may sit from where it was checked. One line further along i
# or j moves a corner 16 px; the model's lattice lands 5.3 px from the
# lawn-checked one on the flat reference and within 1 px of the red line's on
# the red scenery.
CORNER_PX = 7


def _fitted(png: bytes) -> Lattice:
    found = fit_field(png).found
    assert isinstance(found, Lattice), found
    return found


def _assert_corners(lattice: Lattice, expected: dict[str, tuple[float, float]]) -> None:
    square = lattice.map
    corners = {
        "left": square.left,
        "top": square.top,
        "right": square.right,
        "bottom": square.bottom,
    }
    for name, (x, y) in expected.items():
        found = corners[name]
        assert abs(found[0] - x) <= CORNER_PX, (name, found)
        assert abs(found[1] - y) <= CORNER_PX, (name, found)


class TestFit:
    def test_the_flat_reference_fits_the_lattice_checked_against_its_lawn(self) -> None:
        _assert_corners(
            _fitted(DAY),
            {
                "left": (162.8, 503.8),
                "top": (799.9, 25.9),
                "right": (1437.0, 503.8),
                "bottom": (799.9, 981.6),
            },
        )

    def test_a_village_built_to_the_edge_fits_its_red_line_on_lines_2_and_48(self) -> None:
        _assert_corners(
            _fitted(RED),
            {
                "left": (136.7, 438.1),
                "top": (799.2, -58.7),
                "right": (1461.6, 438.1),
                "bottom": (799.2, 935.0),
            },
        )

    def test_the_buildable_square_is_three_lines_inside_the_map(self) -> None:
        lattice = _fitted(RED)
        assert lattice.buildable.left == pytest.approx(lattice.at(3, 3))
        assert lattice.buildable.right == pytest.approx(lattice.at(47, 47))
        assert lattice.map.top == pytest.approx(lattice.at(50, 0))
        # A tile is a period and a third across, which is how the editor frame measured 26.0 px for 19.5.
        assert lattice.tile_width == pytest.approx(lattice.period / 0.75)

    def test_a_point_on_screen_names_the_tile_it_sits_in(self) -> None:
        lattice = _fitted(RED)
        x, y = lattice.at(12.5, 30.25)
        assert lattice.tile_of(x, y) == pytest.approx((12.5, 30.25))

    def test_a_fitted_frame_carries_how_many_edges_showed_and_how_well_it_matched(self) -> None:
        fit = fit_field(RED)
        assert fit.edges == 4
        assert fit.iou is not None
        assert fit.iou >= MIN_IOU

    def test_a_frame_with_no_map_on_it_gives_no_lattice(self) -> None:
        fit = fit_field((FRAMES / "battle_result.png").read_bytes())
        assert (fit.found, fit.iou) == ("no_edges", None)


class TestPicture:
    def test_the_card_row_is_left_as_it_was_and_the_map_is_drawn(self) -> None:
        lattice = _fitted(RED)
        before = open_frame(RED)
        after = Image.open(io.BytesIO(draw_lattice(RED, lattice))).convert("RGB")
        assert (
            ImageChops.difference(after, before).crop((0, CARD_ROW_TOP, 1600, 900)).getbbox()
            is None
        )
        x, y = lattice.at(50, 25)  # the middle of the map's top-right edge, drawn red
        r, g, b = after.getpixel((round(x), round(y)))
        assert r > 200
        assert g < 120
        assert b < 120


class TestDrawCommand:
    def _draw(self, tmp_path: Path, **asked: object) -> commands.DrawReport:
        return commands.draw(DrawOptions(**asked), FrameLog(directory=tmp_path / "own" / "frames"))

    def test_the_lattice_is_drawn_alone_with_its_numbers(self, tmp_path: Path) -> None:
        report = self._draw(tmp_path, png=FRAMES / "battle_red_scenery.png", only="lattice")
        assert report.outcome == "drawn"
        assert (report.grid, report.tactic, report.plan) == (None, None, None)
        assert report.lattice == fit_field(RED).found
        text = commands.draw_text(report)
        assert text.splitlines()[0] == str(report.image)
        left = report.lattice.map.left
        assert f"({left[0]:.0f}, {left[1]:.0f})" in text

    def test_a_lattice_painted_on_a_later_frame_says_where_it_was_measured(
        self, tmp_path: Path
    ) -> None:
        later = FRAMES / "battle_in_progress.png"
        report = self._draw(
            tmp_path, png=FRAMES / "battle_red_scenery.png", only="lattice", on=later
        )
        assert report.lattice == fit_field(RED).found
        assert later.name in commands.draw_text(report)

    def test_a_frame_that_settles_no_lattice_draws_nothing_and_says_why(
        self, tmp_path: Path
    ) -> None:
        report = self._draw(tmp_path, png=FRAMES / "battle_result.png", only="lattice")
        assert (report.outcome, report.image, report.lattice_gap) == (
            "no_lattice",
            None,
            "no_edges",
        )
        assert commands.LATTICE_GAP_LINES["no_edges"] in commands.draw_text(report)

    def test_the_builder_base_has_no_lattice(self, tmp_path: Path) -> None:
        report = self._draw(
            tmp_path, png=FRAMES / "night_flat_reference.png", only="lattice", world="night"
        )
        assert (report.outcome, report.image) == ("on_night", None)

    def test_every_gap_has_a_line_of_its_own(self) -> None:
        assert set(commands.LATTICE_GAP_LINES) == set(get_args(LatticeGap))
        assert len(set(commands.LATTICE_GAP_LINES.values())) == len(commands.LATTICE_GAP_LINES)


class TestLatticeCommand:
    """`ai_coc lattice` over a folder laid out like `battle_screens`."""

    def _screens(self, tmp_path: Path) -> Path:
        """A day folder with a `worlds.tsv` filing one frame under each village, and a scout folder with none."""
        root = tmp_path / "screens"
        (root / "attack").mkdir(parents=True)
        (root / "scout").mkdir()
        (root / "attack" / "red.png").write_bytes(RED)
        (root / "attack" / "night.png").write_bytes(
            (FRAMES / "night_flat_reference.png").read_bytes()
        )
        (root / "attack" / "worlds.tsv").write_text("red\tday\nnight\tnight\n", encoding="utf-8")
        (root / "scout" / "day.png").write_bytes(DAY)
        return root

    def _run(self, tmp_path: Path, *paths: Path, drawing: bool = False) -> commands.LatticeReport:
        return commands.lattice(
            list(paths), FrameLog(directory=tmp_path / "own" / "frames"), drawing=drawing
        )

    def test_every_frame_below_a_folder_is_read_and_night_frames_skipped(
        self, tmp_path: Path
    ) -> None:
        root = self._screens(tmp_path)
        before = sorted(root.rglob("*"))
        report = self._run(tmp_path, root, drawing=True)
        found = {one.path.name: one for one in report.frames}
        assert (found["red.png"].outcome, found["red.png"].world) == ("fitted", "day")
        assert found["red.png"].fit is not None
        assert found["red.png"].fit.found == fit_field(RED).found
        assert (found["night.png"].outcome, found["night.png"].fit) == ("night", None)
        # A frame no `worlds.tsv` names is read as a home village one.
        assert (found["day.png"].outcome, found["day.png"].world) == ("fitted", None)
        drawn = [one.drawn for one in report.frames if one.drawn is not None]
        assert len(drawn) == 2
        assert all(path.parent == tmp_path / "own" / "frames" for path in drawn)
        assert sorted(root.rglob("*")) == before

    def test_the_text_counts_each_outcome_and_gives_each_frame_its_numbers(
        self, tmp_path: Path
    ) -> None:
        report = self._run(tmp_path, self._screens(tmp_path))
        lines = commands.lattice_text(report).splitlines()
        assert lines[0] == "讀了 3 張: fitted 2, night 1"
        [red] = [line for line in lines if "red.png" in line]
        lattice = _fitted(RED)
        assert f"({lattice.map.left[0]:.0f}, {lattice.map.left[1]:.0f})" in red
        assert f"{lattice.period:.3f}" in red

    def test_a_frame_cut_short_is_its_own_outcome_and_the_rest_are_read(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "screens"
        root.mkdir()
        (root / "a_cut.png").write_bytes(DAY[:20000])
        (root / "b_red.png").write_bytes(RED)
        report = self._run(tmp_path, root)
        assert [(one.path.name, one.outcome) for one in report.frames] == [
            ("a_cut.png", "unreadable"),
            ("b_red.png", "fitted"),
        ]
        assert report.frames[0].fit is None

    def test_paths_naming_no_frame_say_so(self, tmp_path: Path) -> None:
        report = self._run(tmp_path, tmp_path / "missing")
        assert (report.outcome, report.frames) == ("no_frames", [])
        assert commands.lattice_text(report) == "給的路徑底下沒有任何 PNG"

    def test_every_outcome_has_a_line_of_its_own(self) -> None:
        assert set(commands.LATTICE_LINES) == set(get_args(LatticeFrameOutcome))
        assert len(set(commands.LATTICE_LINES.values())) == len(commands.LATTICE_LINES)


class TestDrawCli:
    def _main(self, tmp_path: Path, *line: str, command: str = "draw") -> int:
        with (
            patch.object(sys, "argv", ["ai_coc", command, *line]),
            patch.object(cli.RunLog, "open", return_value=cli.RunLog(directory=tmp_path)),
            patch.object(cli, "configure_logging"),
        ):
            return cli.main()

    def test_lattice_writes_every_frame_into_result_json(self, tmp_path: Path) -> None:
        frame = FRAMES / "battle_red_scenery.png"
        assert self._main(tmp_path, str(frame), command="lattice") == 0
        answer = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
        [one] = answer["frames"]
        assert one["outcome"] == "fitted"
        assert set(one["fit"]["found"]["buildable"]) == {"left", "top", "right", "bottom"}

    def test_lattice_over_no_frame_is_not_exit_zero(self, tmp_path: Path) -> None:
        assert self._main(tmp_path, str(tmp_path / "missing"), command="lattice") == 1

    def test_result_json_carries_the_lattices_numbers(self, tmp_path: Path) -> None:
        assert (
            self._main(tmp_path, str(FRAMES / "battle_red_scenery.png"), "--only", "lattice") == 0
        )
        answer = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
        lattice = answer["lattice"]
        assert set(lattice["map"]) == {"left", "top", "right", "bottom"}
        assert lattice["tile_width"] == pytest.approx(lattice["period"] / 0.75)

    def test_no_lattice_is_not_exit_zero(self, tmp_path: Path) -> None:
        assert (
            self._main(
                tmp_path, str(FRAMES / "night_flat_reference.png"), "--night", "--only", "lattice"
            )
            == 1
        )
