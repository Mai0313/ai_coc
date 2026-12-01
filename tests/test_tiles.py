"""Plans that name tiles: the plan file, the red line along one side, the troop line laid by tile, and the UI a drop is kept off."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from ai_coc import plans, commands
from ai_coc.ui import attack
from ai_coc.models import (
    Lattice,
    FrameLog,
    TileSpan,
    AppConfig,
    TileFlank,
    TilePoint,
    AttackPlan,
    AttackStep,
    AdbEndpoint,
    DrawOptions,
    ScreenPoint,
    AttackOptions,
    DisplayTarget,
    LootThresholds,
)
from ai_coc.ui.attack import (
    EDGE_INSET,
    LOOT_PANEL,
    STOCK_BARS,
    LINE_POINTS,
    BOOST_BUTTONS,
    AttackRunner,
    tile_line,
    deploy_line,
    troop_tiles,
    planned_drops,
    clear_of_controls,
)
from ai_coc.adapters.adb import AdbController
from ai_coc.parsers.lattice import read_lattice, outermost_red

FRAMES = Path(__file__).parent / "frames"
# A village built to the edge, its red line on lines 2 and 48 both ways.
RED = (FRAMES / "battle_red_scenery.png").read_bytes()
DAY = (FRAMES / "battle_flat_reference.png").read_bytes()
NIGHT = (FRAMES / "night_flat_reference.png").read_bytes()
DAY_CAMERA = (0, 102)


def _written(name: str) -> AttackPlan:
    """A shipped plan as its file names it, tiles and all, before `plans.on_screen`."""
    return AttackPlan.model_validate_json((plans.PLAN_DIR / f"{name}.json").read_text("utf-8"))


TOP_RIGHT = _written("dragon_balloon_top_right")


def _lattice(png: bytes) -> Lattice:
    found = read_lattice(png)
    assert isinstance(found, Lattice), found
    return found


def _clock(plan: AttackPlan | object) -> list[tuple[str, int]]:
    """Each step that is not a wait, at the second of the plan's own clock."""
    assert isinstance(plan, AttackPlan)
    clock, out = 0, []
    for step in plan.steps:
        if step.act == "wait":
            clock += step.seconds
        else:
            out.append((step.act, clock))
    return out


def _troops(*at: tuple[float, float]) -> AttackStep:
    return AttackStep(
        act="troops", who="unknown", at=[TilePoint(i=i, j=j) for i, j in at], seconds=0
    )


class TestPlanFile:
    def test_the_dragon_plan_names_side_b_from_j4_to_j20_on_the_agreed_clock(self) -> None:
        assert isinstance(TOP_RIGHT, AttackPlan)
        assert TOP_RIGHT.tiled
        assert TOP_RIGHT.tile_span == TileSpan(side="B", start=4, end=20)
        # No screen line, so the loop's preset flank for the camera is the plan's side.
        assert (TOP_RIGHT.deploy_start, TOP_RIGHT.deploy_from) == (None, "top_right")
        # The user, 2026-12-01: abilities and the first rage at 3 s, freeze at 11, rage at 12.
        assert _clock(TOP_RIGHT) == [
            ("hero", 0), ("ability", 0), ("troops", 0), ("hero", 0), ("siege", 0),
            ("ability", 3), ("rage", 3), ("freeze", 11), ("rage", 12),
        ]  # fmt: skip

    def test_a_plan_read_in_tiles_plays_in_screen_points_at_the_reference_camera(self) -> None:
        """No battle fits a lattice any more; tiles turn into screen points as the plan is read (the user, 2026-12-01)."""
        plan = plans.resolve("valkyrie_haste_top_right")
        assert isinstance(plan, AttackPlan)
        assert not plan.tiled
        written = _written("valkyrie_haste_top_right")
        assert len(plan.steps) == len(written.steps)
        # The troop line goes one tile in from the edge it names, B (50, 10) to (50, 30).
        line = plan.acts("troops")[0].at
        assert [p.pixels() for p in line if isinstance(p, ScreenPoint)] == [(921, 40), (1190, 242)]
        # The siege's top corner is above the screen until the loop drags the camera down.
        siege = plan.acts("siege")[0].at[0]
        assert isinstance(siege, ScreenPoint)
        assert siege.y_pct < 0

    def test_the_valkyrie_plan_names_side_b_from_j10_to_j30_and_casts_haste(self) -> None:
        plan = _written("valkyrie_haste_top_right")
        assert isinstance(plan, AttackPlan)
        assert plan.tile_span == TileSpan(side="B", start=10, end=30)
        assert [len(step.at) for step in plan.acts("haste")] == [4, 4, 3]
        assert not plan.acts("rage")
        # The siege goes with the second haste row (the user, 2026-12-01).
        assert ("siege", 5) in _clock(plan)
        # The third row follows the second by 3 s (the user, 2026-12-01: a little sooner than 5).
        assert [at for act, at in _clock(plan) if act == "haste"] == [0, 5, 8]

    def test_a_shipped_name_is_a_file_and_the_screen_plan_names_no_tile(self) -> None:
        """No name stands for another file; a battle with no lattice needs a plan in screen points."""
        assert "flat" not in plans.NAMES
        assert {"day_flat", "dragon_balloon_top_right", "night_flat"} <= set(plans.NAMES)
        assert plans.default_day() == plans.no_lattice() == plans.resolve("day_flat.json")
        assert plans.default_night() == plans.resolve("night_flat")
        assert plans.default_day() != TOP_RIGHT
        assert not plans.no_lattice().tiled
        assert plans.no_lattice().tile_span is None

    @pytest.mark.parametrize(
        "at",
        [
            [(50, 4)],
            [(50, 4), (0, 20)],
            [(40, 4), (50, 20)],
            [(50, 4), (50, 4)],
            [(50, 4), (50, 20), (50, 30)],
        ],
        ids=["one", "two_edges", "inside", "same", "three"],
    )
    def test_a_troops_step_naming_tiles_names_two_apart_on_one_edge(
        self, at: list[tuple[float, float]]
    ) -> None:
        with pytest.raises(ValidationError):
            AttackPlan(steps=[_troops(*at)])

    def test_a_troops_step_mixing_a_tile_and_a_screen_point_is_refused(self) -> None:
        step = {"act": "troops", "who": "unknown", "seconds": 0}
        mixed = [{"i": 50, "j": 4}, {"x_pct": 60, "y_pct": 20}]
        with pytest.raises(ValidationError):
            AttackPlan.model_validate({"steps": [{**step, "at": mixed}]})

    def test_a_corner_counts_for_both_edges_it_joins(self) -> None:
        plan = AttackPlan(steps=[_troops((50, 0), (50, 20))])
        assert plan.tile_span == TileSpan(side="B", start=0, end=20)

    def test_gemini_is_never_asked_for_a_tile(self) -> None:
        """Its schema is the plan's; a tile is for written plans alone."""
        schema = json.dumps(AttackPlan.model_json_schema())
        assert "TilePoint" not in schema
        assert '"i"' not in schema

    def test_a_name_written_for_the_home_village_alone_plays_it(self) -> None:
        """`--plan dragon_balloon_top_right` on the builder base ends the series rather than loading a missing file."""
        chosen = commands._chosen_plans(
            AttackOptions(plan="dragon_balloon_top_right"), AppConfig()
        )
        assert (chosen.plan, chosen.world) == (plans.on_screen(TOP_RIGHT), "day")

    def test_a_name_is_read_with_or_without_json_and_a_path_when_no_name_fits(
        self, tmp_path: Path
    ) -> None:
        assert plans.resolve("night_flat") == plans.resolve("night_flat.json")
        written = tmp_path / "mine.json"
        written.write_text(TOP_RIGHT.model_dump_json(), encoding="utf-8")
        assert plans.resolve(str(written)) == plans.on_screen(TOP_RIGHT)
        with pytest.raises(FileNotFoundError, match="night_flat"):
            plans.resolve("nothing_here")
        assert plans.is_ai("ai")
        assert plans.is_ai("AI")
        assert not plans.is_ai("night_flat")


class TestSideRed:
    def test_a_village_built_to_the_edge_reads_its_red_line_two_tiles_in(self) -> None:
        lattice = _lattice(RED)
        for side in ("A", "B"):
            assert outermost_red(RED, lattice, TileSpan(side=side, start=4, end=20)) == 2

    def test_no_red_line_on_the_stretch_says_so(self) -> None:
        result = (FRAMES / "battle_result.png").read_bytes()
        assert outermost_red(result, _lattice(RED), TileSpan(side="B", start=4, end=20)) is None


class TestTroopLine:
    def _tiles(self) -> TileFlank:
        assert isinstance(TOP_RIGHT, AttackPlan)
        tiles = troop_tiles(RED, _lattice(RED), TOP_RIGHT)
        assert tiles is not None
        return tiles

    def test_the_line_lies_straight_on_the_line_just_outside_the_red_line(self) -> None:
        tiles = self._tiles()
        assert (tiles.red, tiles.depth) == (2, 1)
        ends = tile_line(tiles)
        assert ends is not None
        for x, y in deploy_line(LINE_POINTS, *ends):
            i, j = tiles.lattice.tile_of(x, y)
            assert i == pytest.approx(49, abs=0.1)
            assert 4 - 0.1 <= j <= 20 + 0.1

    def test_the_end_above_the_screen_is_cut_off_not_pulled_in(self) -> None:
        """This camera puts the map's top corner 58 px above the screen, so j4 on line 49 is off it."""
        tiles = self._tiles()
        ends = tile_line(tiles)
        assert ends is not None
        start = tiles.lattice.tile_of(*ends[0])
        assert start[0] == pytest.approx(49, abs=0.1)
        assert 4 < start[1] < 6
        assert ends[0][1] >= 0

    def test_a_line_pushed_out_stops_half_a_tile_short_of_the_map_edge(self) -> None:
        tiles = self._tiles()
        for pushed in range(attack.DEPLOY_ATTEMPTS):
            ends = tile_line(tiles, pushed)
            assert ends is not None
            for end in ends:
                i, _ = tiles.lattice.tile_of(*end)
                assert i <= 50 - EDGE_INSET + 0.1

    def test_the_band_runs_from_the_map_edge_to_the_red_line(self) -> None:
        tiles = self._tiles()
        corners = [tiles.lattice.tile_of(*corner) for corner in tiles.band()]
        assert [round(i) for i, _ in corners] == [50, 50, 48, 48]
        assert [round(j) for _, j in corners] == [4, 20, 20, 4]


class TestDropField:
    def test_the_top_of_the_screen_takes_a_drop(self) -> None:
        """The playfield's y 105 is the red-line search's range, not UI."""
        assert clear_of_controls((840, 20)) == (840, 20)
        assert clear_of_controls((840, -30)) == (840, 0)

    def test_a_drop_under_the_loot_panel_or_the_resource_bars_is_pushed_down(self) -> None:
        assert clear_of_controls((100, 100)) == (100, LOOT_PANEL[1])
        assert clear_of_controls((1400, 100)) == (1400, STOCK_BARS[1])

    def test_a_drop_on_the_scout_screens_boost_buttons_is_lifted(self) -> None:
        assert clear_of_controls((500, 680)) == (500, BOOST_BUTTONS[2])
        assert clear_of_controls((800, 680)) == (800, 680)


def _runner() -> AttackRunner:
    return AttackRunner(
        adb=AdbController(endpoint=AdbEndpoint(port=16384)),
        display=DisplayTarget(logical_id="1", physical_id="2"),
        world="day",
        thresholds=LootThresholds(),
        plan=TOP_RIGHT,
    )


class TestFallbacks:
    def _flank(
        self, frame: bytes, panned: tuple[int, int] = (0, 0)
    ) -> tuple[AttackRunner, tuple[tuple[tuple[int, int], ...], AttackPlan]]:
        runner = _runner()
        runner._panned = panned
        with (
            patch.object(AttackRunner, "_clear_flank", lambda _self, shot, _preset: shot),
            patch.object(AttackRunner, "_keep_opening"),
        ):
            return runner, runner._flank(frame, TOP_RIGHT)

    def test_a_frame_with_no_lattice_plays_and_draws_the_flat_plan(self) -> None:
        assert not isinstance(read_lattice(NIGHT), Lattice)
        runner, (_, played) = self._flank(NIGHT)
        assert played == plans.no_lattice()
        assert runner.played == plans.no_lattice()
        tactic = planned_drops(TOP_RIGHT, NIGHT)
        assert tactic.lattice_gap is not None
        assert tactic.steps == planned_drops(plans.no_lattice(), NIGHT).steps

    def test_a_stretch_whose_red_line_will_not_read_takes_the_plans_preset_flank(self) -> None:
        """Bent onto the red line as any preset is, while the spells still land by tile."""
        preset = AttackPlan(
            deploy_from="top_right",
            steps=[AttackStep(act="troops", who="unknown", at=[], seconds=0)],
        )
        with patch.object(attack, "outermost_red", return_value=None):
            tactic = planned_drops(TOP_RIGHT, DAY, DAY_CAMERA)
            runner, (_, played) = self._flank(DAY, DAY_CAMERA)
        assert (tactic.lattice is not None, tactic.tiles) == (True, None)
        troops = next(step for step in tactic.steps if step.act == "troops")
        expected = next(step for step in planned_drops(preset, DAY, DAY_CAMERA).steps)
        assert troops.lines == expected.lines
        assert played == TOP_RIGHT
        assert (runner._tiles, runner._lattice) == (None, tactic.lattice)
        start, end = attack.DEPLOY_LINES["top_right"]
        assert runner._preset == ((start[0], start[1] + 102), (end[0], end[1] + 102))

    def test_a_tile_line_that_takes_nothing_is_pushed_a_tile_out(self) -> None:
        runner, (anchors, _) = self._flank(RED)
        assert runner._tiles is not None
        assert anchors == runner._preset
        lattice = runner._tiles.lattice
        first = [lattice.tile_of(*point)[0] for point in runner._troop_line(anchors, 0)]
        pushed = [lattice.tile_of(*point)[0] for point in runner._troop_line(anchors, 1)]
        assert all(i == pytest.approx(49, abs=0.1) for i in first)
        assert all(i == pytest.approx(50 - EDGE_INSET, abs=0.1) for i in pushed)


class TestPicture:
    def test_a_tile_plan_is_drawn_as_the_screen_points_a_battle_plays(
        self, tmp_path: Path
    ) -> None:
        """What `draw` shows is what runs: the plan's screen points, not a fit of this frame's lattice."""
        report = commands.draw(
            DrawOptions(png=FRAMES / "battle_red_scenery.png", plan="dragon_balloon_top_right"),
            FrameLog(directory=tmp_path / "own" / "frames"),
        )
        assert report.tactic is not None
        assert report.tactic.tiles is None
        assert report.tactic.lattice is None
        assert "day_flat" not in commands.draw_text(report)


class TestHaste:
    """Haste casts from the spell cards that are not freeze, the bucket rage casts from."""

    def test_haste_and_rage_share_one_count_of_the_cards_bottles(self) -> None:
        """A haste step after a rage one is the last of that bucket and empties it."""
        rage = AttackStep(act="rage", who="unknown", at=[TilePoint(i=40, j=10)], seconds=0)
        haste = AttackStep(act="haste", who="unknown", at=[TilePoint(i=30, j=10)], seconds=0)
        wait = AttackStep(act="wait", who="unknown", at=[], seconds=3)
        plan = AttackPlan(steps=[rage, wait, haste])
        steps = planned_drops(plan, DAY, DAY_CAMERA).steps
        # The reference row holds six non-freeze bottles: one to the first step, five to the last.
        assert [(step.act, len(step.at)) for step in steps] == [("rage", 1), ("haste", 5)]

    def test_neighbouring_haste_steps_fold_into_one_cast(self) -> None:
        one = AttackStep(act="haste", who="unknown", at=[TilePoint(i=40, j=10)], seconds=0)
        two = AttackStep(act="haste", who="unknown", at=[TilePoint(i=40, j=19)], seconds=0)
        assert [len(step.at) for step in attack.merged([one, two])] == [2]


def test_a_screen_point_plan_still_reads_as_before() -> None:
    step = AttackStep(act="hero", who="queen", at=[ScreenPoint(x_pct=20, y_pct=40)], seconds=0)
    assert attack.plan_point(step.at[0], (0, 102), None) == (320, 462)
