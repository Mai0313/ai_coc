"""Plans on each battle's own lattice, the home village's and the builder base's: the plan file, the refused ground along one side, the troop line laid by tile, and the UI a drop is kept off."""

from __future__ import annotations

import json
from pathlib import Path
import functools
from unittest.mock import patch

import numpy as np
import pytest
from pydantic import ValidationError

from ai_coc import plans, commands
from ai_coc.ui import attack
from ai_coc.models import (
    Lattice,
    MapSide,
    FrameLog,
    TileSpan,
    AppConfig,
    NightPlan,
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
    side_tile,
)
from ai_coc.adapters import ground
from ai_coc.ui.attack import (
    EDGE_INSET,
    LOOT_PANEL,
    STOCK_BARS,
    LINE_POINTS,
    NIGHT_LANES,
    DEPLOY_LINES,
    BOOST_BUTTONS,
    AttackRunner,
    tile_line,
    deploy_line,
    screen_span,
    troop_tiles,
    planned_drops,
    clear_of_controls,
    deploy_candidates,
)
from ai_coc.adapters.adb import AdbController
from ai_coc.parsers.ground import HUDS, HUD_BUTTONS, CARD_ROW_TOP, refused_depth

FRAMES = Path(__file__).parent / "frames"
# A village built to the edge: the ground the game refuses starts two tiles in on every side.
RED = (FRAMES / "battle_red_scenery.png").read_bytes()
DAY = (FRAMES / "battle_flat_reference.png").read_bytes()
NIGHT = (FRAMES / "night_flat_reference.png").read_bytes()
# A builder base's two stages, each on its countdown before the first drop.
STAGE_ONE = (FRAMES / "night_countdown.png").read_bytes()
STAGE_TWO = (FRAMES / "night_stage2_cards.png").read_bytes()
SIDE_A = TileSpan(side="A", start=34, end=0)
DAY_CAMERA = (0, 102)
BOOST_ARMY = HUD_BUTTONS[1]


def _written(name: str) -> AttackPlan:
    """A shipped plan as its file names it."""
    return AttackPlan.model_validate_json((plans.PLAN_DIR / f"{name}.json").read_text("utf-8"))


TOP_RIGHT = _written("dragon_balloon_top_right")


@functools.cache
def _field(png: bytes, world: str = "day") -> tuple[Lattice, np.ndarray]:
    found = ground.read_field(png, world)  # type: ignore[arg-type]
    assert not isinstance(found, str), found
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

    def test_a_plan_read_in_tiles_keeps_them_and_the_reference_camera_turns_them_into_points(
        self,
    ) -> None:
        plan = plans.resolve("valkyrie_haste_top_right")
        assert plan == _written("valkyrie_haste_top_right")
        assert isinstance(plan, AttackPlan)
        assert plan.tiled
        screen = plans.on_screen(plan)
        assert not screen.tiled
        assert len(screen.steps) == len(plan.steps)
        # The troop line goes one tile in from the edge it names, B (50, 10) to (50, 30).
        line = screen.acts("troops")[0].at
        assert [p.pixels() for p in line if isinstance(p, ScreenPoint)] == [(921, 40), (1190, 242)]
        # The siege's top corner is above the screen until the loop drags the camera down.
        siege = screen.acts("siege")[0].at[0]
        assert isinstance(siege, ScreenPoint)
        assert siege.y_pct < 0

    def test_the_valkyrie_plan_names_side_b_from_j10_to_j30_and_casts_haste(self) -> None:
        plan = _written("valkyrie_haste_top_right")
        assert isinstance(plan, AttackPlan)
        assert plan.tile_span == TileSpan(side="B", start=10, end=30)
        assert [len(step.at) for step in plan.acts("haste")] == [11]
        assert not plan.acts("rage")
        assert ("siege", 5) in _clock(plan)
        # Every bottle goes in the first batch (the user, 2026-12-13: haste lasts longer than he thought).
        assert [at for act, at in _clock(plan) if act == "haste"] == [0]

    def test_a_shipped_name_is_a_file_and_the_default_plan_names_no_tile(self) -> None:
        assert "flat" not in plans.NAMES
        assert {"day_flat", "dragon_balloon_top_right", "night_flat"} <= set(plans.NAMES)
        assert plans.default_day() == plans.resolve("day_flat.json")
        assert plans.default_night() == plans.resolve("night_flat")
        assert plans.default_day() != TOP_RIGHT
        assert not plans.default_day().tiled
        assert plans.default_day().tile_span is None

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

    def test_a_tile_the_reference_camera_cannot_place_is_refused_on_loading(
        self, tmp_path: Path
    ) -> None:
        """A battle with no lattice plays on that camera, so the file is refused before a battle pays for it."""
        data = json.loads((plans.PLAN_DIR / "valkyrie_haste_top_right.json").read_text("utf-8"))
        hero = next(step for step in data["steps"] if step["act"] == "hero")
        # Two tiles from the bottom corner, below the reference camera's screen.
        data["steps"].append({**hero, "at": [{"i": 0, "j": 48}]})
        path = tmp_path / "low.json"
        path.write_text(json.dumps(data), "utf-8")
        with pytest.raises(ValidationError):
            plans.load(path)
        with pytest.raises(ValidationError):
            plans.resolve(str(path))

    def test_a_corner_counts_for_both_edges_it_joins(self) -> None:
        plan = AttackPlan(steps=[_troops((50, 0), (50, 20))])
        assert plan.tile_span == TileSpan(side="B", start=0, end=20)

    @pytest.mark.parametrize("kind", [AttackPlan, NightPlan])
    def test_gemini_is_never_asked_for_a_tile(self, kind: type[AttackPlan | NightPlan]) -> None:
        """Its schema is the plan's, a point a bare reference as it always was; a tile is for written plans alone."""
        schema = json.dumps(kind.model_json_schema())
        assert "TilePoint" not in schema
        assert '"i"' not in schema
        assert '"$ref": "#/$defs/ScreenPoint",' not in schema

    def test_the_builder_base_plan_names_the_whole_of_side_a(self) -> None:
        plan = plans.default_night()
        assert (plan.tiled, plan.tile_span, plan.deploy_from) == (True, SIDE_A, "top_left")

    @pytest.mark.parametrize(
        "ends",
        [
            [{"i": 34, "j": 0}, {"i": 0, "j": 34}],
            [{"i": 34, "j": 0}, {"i": 34, "j": 0}],
            [{"i": 50, "j": 0}, {"i": 0, "j": 0}],
            [{"i": 34, "j": 0}, {"x_pct": 14, "y_pct": 42}],
        ],
        ids=["two_edges", "same", "off_the_map", "mixed"],
    )
    def test_a_night_line_naming_tiles_names_two_apart_on_one_edge_of_its_34_tile_map(
        self, ends: list[dict[str, float]]
    ) -> None:
        with pytest.raises(ValidationError):
            NightPlan.model_validate({
                "deploy_start": ends[0],
                "deploy_end": ends[1],
                "hero_points": [],
                "troops_after": 4,
            })

    def test_a_machine_tile_off_the_builder_bases_map_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            NightPlan(
                deploy_start=TilePoint(i=34, j=0),
                deploy_end=TilePoint(i=0, j=0),
                hero_points=[TilePoint(i=40, j=2)],
                troops_after=4,
            )

    def test_a_name_written_for_the_home_village_alone_plays_it(self) -> None:
        """`--plan dragon_balloon_top_right` on the builder base ends the series rather than loading a missing file."""
        chosen = commands._chosen_plans(
            AttackOptions(plan="dragon_balloon_top_right"), AppConfig()
        )
        assert (chosen.plan, chosen.world) == (TOP_RIGHT, "day")

    def test_a_name_is_read_with_or_without_json_and_a_path_when_no_name_fits(
        self, tmp_path: Path
    ) -> None:
        assert plans.resolve("night_flat") == plans.resolve("night_flat.json")
        written = tmp_path / "mine.json"
        written.write_text(TOP_RIGHT.model_dump_json(), encoding="utf-8")
        assert plans.resolve(str(written)) == TOP_RIGHT
        with pytest.raises(FileNotFoundError, match="night_flat"):
            plans.resolve("nothing_here")
        assert plans.is_ai("ai")
        assert plans.is_ai("AI")
        assert not plans.is_ai("night_flat")


class TestRefusedGround:
    def test_a_village_built_to_the_edge_is_refused_from_two_tiles_in(self) -> None:
        lattice, no_deploy = _field(RED)
        for side in ("A", "B"):
            assert refused_depth(no_deploy, lattice, TileSpan(side=side, start=4, end=20)) == 2

    def test_a_stretch_with_no_refused_ground_says_so(self) -> None:
        lattice, no_deploy = _field(RED)
        empty = np.zeros_like(no_deploy)
        assert refused_depth(empty, lattice, TileSpan(side="B", start=4, end=20)) is None

    @pytest.mark.parametrize(
        ("hidden", "side"),
        [((0, CARD_ROW_TOP, 1600, 900), "D"), (BOOST_ARMY, "C")],
        ids=["card_row", "boost_button"],
    )
    def test_refused_ground_the_ui_hides_counts_for_nothing(
        self, hidden: tuple[int, int, int, int], side: MapSide
    ) -> None:
        """The model leaves the buttons out of its refused ground while they are drawn, so ground under them is not read either way."""
        lattice, no_deploy = _field(RED)
        h, w = no_deploy.shape
        left, top, right, bottom = hidden
        refused = np.zeros_like(no_deploy)
        refused[
            int(np.ceil(top * h / 900)) : int(bottom * h / 900),
            int(np.ceil(left * w / 1600)) : int(right * w / 1600),
        ] = 1
        walked = (lattice.at(*side_tile(side, d, a)) for d in range(26) for a in range(10, 41))
        assert any(left < x < right and top < y < bottom for x, y in walked)
        assert refused_depth(refused, lattice, TileSpan(side=side, start=10, end=40)) is None


class TestTroopLine:
    def _tiles(self) -> TileFlank:
        lattice, no_deploy = _field(RED)
        assert TOP_RIGHT.tile_span is not None
        tiles = troop_tiles(no_deploy, lattice, TOP_RIGHT.tile_span)
        assert tiles is not None
        return tiles

    def test_the_line_lies_straight_one_line_outside_the_refused_ground(self) -> None:
        tiles = self._tiles()
        assert (tiles.refused, tiles.depth) == (2, 1)
        ends = tile_line(tiles)
        assert ends is not None
        for x, y in deploy_line(LINE_POINTS, *ends):
            i, j = tiles.lattice.tile_of(x, y)
            assert i == pytest.approx(49, abs=0.1)
            assert 4 - 0.1 <= j <= 20 + 0.1

    def test_the_end_above_the_screen_is_cut_off_not_pulled_in(self) -> None:
        """This camera puts the map's top corner about 60 px above the screen, so j4 on line 49 is off it."""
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

    def test_the_band_runs_from_the_map_edge_to_the_refused_ground(self) -> None:
        tiles = self._tiles()
        corners = [tiles.lattice.tile_of(*corner) for corner in tiles.band()]
        assert [round(i) for i, _ in corners] == [50, 50, 48, 48]
        assert [round(j) for _, j in corners] == [4, 20, 20, 4]

    def test_a_line_drawn_on_screen_runs_beside_the_edge_nearest_its_middle(self) -> None:
        lattice = Lattice(period=20, u0=336, v0=530)
        ends = tuple((round(x), round(y)) for x, y in (lattice.at(10, 1.5), lattice.at(30, 2.5)))
        span = screen_span(ends, lattice)
        assert span.side == "A"
        assert (span.start, span.end) == pytest.approx((10, 30), abs=0.1)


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


def _runner(plan: AttackPlan | NightPlan = TOP_RIGHT) -> AttackRunner:
    return AttackRunner(
        adb=AdbController(endpoint=AdbEndpoint(port=16384)),
        display=DisplayTarget(logical_id="1", physical_id="2"),
        world="night" if isinstance(plan, NightPlan) else "day",
        thresholds=LootThresholds(),
        plan=plan,
    )


def _flank[Plan: (AttackPlan, NightPlan)](
    frame: bytes, plan: Plan, panned: tuple[int, int] = (0, 0)
) -> tuple[AttackRunner, tuple[tuple[tuple[int, int], ...], Plan | AttackPlan]]:
    runner = _runner(plan)
    runner._panned = panned
    with (
        patch.object(AttackRunner, "_clear_flank", lambda _self, shot, _preset: shot),
        patch.object(AttackRunner, "_keep_opening"),
    ):
        return runner, runner._flank(frame, plan)


class TestFlank:
    def test_a_frame_with_no_lattice_plays_and_draws_the_plan_on_the_reference_camera(
        self,
    ) -> None:
        assert ground.read_field(NIGHT) == "off_scale"
        runner, (anchors, played) = _flank(NIGHT, TOP_RIGHT)
        assert played == runner.played == plans.on_screen(TOP_RIGHT)
        assert anchors == deploy_candidates(played)[0]
        assert (runner._lattice, runner._tiles) == (None, None)
        tactic = planned_drops(TOP_RIGHT, NIGHT)
        assert tactic.lattice_gap == "off_scale"
        assert tactic.steps == planned_drops(plans.on_screen(TOP_RIGHT), NIGHT).steps

    def test_without_the_model_installed_every_frame_says_so(self, tmp_path: Path) -> None:
        assert ground.GroundModel.load(tmp_path) is None
        with patch.object(ground, "ground_model", return_value=None):
            assert ground.read_field(DAY) == "no_model"
            assert ground.fit_field(DAY).found == "no_model"
            assert planned_drops(TOP_RIGHT, DAY, DAY_CAMERA).lattice_gap == "no_model"

    def test_a_stretch_where_no_refused_ground_reads_takes_the_plans_preset_flank(self) -> None:
        """The plan's own line on the reference camera, unbent, while the spells still land by tile."""
        with patch.object(attack, "refused_depth", return_value=None):
            tactic = planned_drops(TOP_RIGHT, DAY, DAY_CAMERA)
            expected = planned_drops(plans.on_screen(TOP_RIGHT), DAY, DAY_CAMERA)
            runner, (anchors, played) = _flank(DAY, TOP_RIGHT, DAY_CAMERA)
        assert (tactic.lattice is not None, tactic.tiles) == (True, None)
        troops = next(step for step in tactic.steps if step.act == "troops")
        assert troops.lines == next(step for step in expected.steps if step.act == "troops").lines
        assert played == TOP_RIGHT
        assert (runner._tiles, runner._lattice) == (None, tactic.lattice)
        preset = deploy_candidates(plans.on_screen(TOP_RIGHT))[0]
        assert anchors == tuple((x, y + 102) for x, y in preset)

    def test_a_tile_line_that_takes_nothing_is_pushed_a_tile_out(self) -> None:
        runner, (anchors, _) = _flank(RED, TOP_RIGHT)
        assert runner._tiles is not None
        assert anchors == tile_line(runner._tiles)
        lattice = runner._tiles.lattice
        first = [lattice.tile_of(*point)[0] for point in runner._troop_line(anchors, 0)]
        pushed = [lattice.tile_of(*point)[0] for point in runner._troop_line(anchors, 1)]
        assert all(i == pytest.approx(49, abs=0.1) for i in first)
        assert all(i == pytest.approx(50 - EDGE_INSET, abs=0.1) for i in pushed)

    def test_a_screen_point_plan_lays_its_troops_beside_the_edge_its_line_runs_along(self) -> None:
        flat = plans.default_day()
        runner, (anchors, played) = _flank(DAY, flat, DAY_CAMERA)
        assert played == flat
        assert runner._tiles is not None
        assert runner._tiles.span.side == "A"
        assert anchors == tile_line(runner._tiles)

    def test_a_builder_base_frame_with_no_lattice_takes_the_preset_flank_in_lanes(self) -> None:
        night = plans.default_night()
        with patch.object(attack, "read_field", return_value="no_edges"):
            runner, (anchors, played) = _flank(STAGE_ONE, night)
            tactic = planned_drops(night, STAGE_ONE)
        assert played == night
        assert anchors == DEPLOY_LINES["top_left"]
        assert (runner._lattice, runner._tiles) == (None, None)
        assert len(runner._lanes(anchors, 0)) == NIGHT_LANES
        assert tactic.lattice_gap == "no_edges"
        troops = next(step for step in tactic.steps if step.act == "troops")
        assert troops.lines == runner._lanes(anchors, 0)


class TestNight:
    """The builder base on its own model's 34-tile lattice, on both stages."""

    @pytest.mark.parametrize("png", [STAGE_ONE, STAGE_TWO], ids=["stage_one", "stage_two"])
    def test_both_stages_fit_the_34_tile_map(self, png: bytes) -> None:
        lattice, _ = _field(png, "night")
        assert (lattice.world, lattice.tiles, lattice.buildable) == ("night", 34, None)

    def test_the_countdown_and_the_name_plates_are_not_read_as_refused_ground(self) -> None:
        """Read as refused, they put every line on the map's outermost tile."""
        lattice, no_deploy = _field(STAGE_ONE, "night")
        assert refused_depth(no_deploy, lattice, SIDE_A) == 3
        with patch.dict(HUDS, {"night": ()}):
            assert refused_depth(no_deploy, lattice, SIDE_A) == 0

    @pytest.mark.parametrize(
        ("png", "refused"), [(STAGE_ONE, 3), (STAGE_TWO, 5)], ids=["stage_one", "stage_two"]
    )
    def test_the_flat_plan_lays_its_troops_on_one_line_a_tile_outside_the_refused_ground(
        self, png: bytes, refused: int
    ) -> None:
        night = plans.default_night()
        runner, (anchors, played) = _flank(png, night)
        assert played == night
        tiles = runner._tiles
        assert tiles is not None
        assert (tiles.span, tiles.refused, tiles.depth) == (SIDE_A, refused, refused - 1)
        assert anchors == tile_line(tiles)
        [line] = runner._lanes(anchors, 0)
        assert line == deploy_line(LINE_POINTS, *anchors)
        [pushed] = runner._lanes(anchors, 1)
        lattice = tiles.lattice
        assert all(
            lattice.tile_of(*point)[1] == pytest.approx(refused - 1, abs=0.1) for point in line
        )
        assert all(
            lattice.tile_of(*point)[1] == pytest.approx(refused - 2, abs=0.1) for point in pushed
        )

    def test_a_line_drawn_on_screen_lays_its_troops_beside_the_edge_it_runs_along(self) -> None:
        """The planner's line, as at home: one drawn a tile in from the top-right edge goes along side B, over the stretch it spans."""
        lattice, _ = _field(STAGE_ONE, "night")
        start, end = (
            ScreenPoint(x_pct=x / 16, y_pct=y / 9)
            for x, y in (lattice.at(33, 3), lattice.at(33, 15))
        )
        drawn = NightPlan(
            deploy_from="top_right",
            deploy_start=start,
            deploy_end=end,
            hero_points=[],
            troops_after=4,
        )
        runner, (anchors, _) = _flank(STAGE_ONE, drawn)
        assert runner._tiles is not None
        span = runner._tiles.span
        assert (span.side, round(span.start), round(span.end)) == ("B", 3, 15)
        assert anchors == tile_line(runner._tiles)

    def test_a_machine_aimed_at_a_tile_lands_there_and_without_a_lattice_takes_the_shared_spot(
        self,
    ) -> None:
        aimed = plans.default_night().model_copy(update={"hero_points": [TilePoint(i=20, j=1)]})
        lattice, _ = _field(STAGE_ONE, "night")
        spot = tuple(round(value) for value in lattice.at(20, 1))
        runner, _ = _flank(STAGE_ONE, aimed)
        assert runner._spots(aimed.hero_points, [164]) == {164: spot}
        assert planned_drops(aimed, STAGE_ONE).steps[0].at == [spot]
        with patch.object(attack, "read_field", return_value="no_edges"):
            runner, _ = _flank(STAGE_ONE, aimed)
            assert runner._spots(aimed.hero_points, [164]) == {}
            shared = planned_drops(plans.default_night(), STAGE_ONE).steps[0].at
            assert planned_drops(aimed, STAGE_ONE).steps[0].at == shared


class TestPicture:
    def test_a_tile_plan_is_drawn_on_this_frames_lattice(self, tmp_path: Path) -> None:
        report = commands.draw(
            DrawOptions(png=FRAMES / "battle_red_scenery.png", plan="dragon_balloon_top_right"),
            FrameLog(directory=tmp_path / "own" / "frames"),
        )
        assert report.tactic is not None
        assert report.tactic.tiles is not None
        assert (report.on_lattice, report.grid) == (True, None)
        assert "綠色帶" in commands.draw_text(report)

    def test_a_night_tile_plan_is_drawn_on_the_builder_bases_own_lattice(
        self, tmp_path: Path
    ) -> None:
        asked = DrawOptions(png=FRAMES / "night_countdown.png", plan="night_flat", world="night")
        report = commands.draw(asked, FrameLog(directory=tmp_path / "own" / "frames"))
        assert report.tactic is not None
        assert report.tactic.tiles is not None
        assert (report.on_lattice, report.grid) == (True, None)
        text = commands.draw_text(report)
        assert "綠色帶" in text
        assert "34 格地圖" in text
        with patch.object(attack, "read_field", return_value="no_edges"):
            report = commands.draw(asked, FrameLog(directory=tmp_path / "gap" / "frames"))
        assert "部隊走計畫的預設邊線" in commands.draw_text(report)

    def test_a_screen_point_plan_keeps_the_grid_it_is_named_on(self, tmp_path: Path) -> None:
        report = commands.draw(
            DrawOptions(
                png=FRAMES / "battle_flat_reference.png", camera=DAY_CAMERA, plan="day_flat"
            ),
            FrameLog(directory=tmp_path / "own" / "frames"),
        )
        assert report.tactic is not None
        assert report.tactic.tiles is not None
        assert not report.on_lattice
        assert report.grid is not None
        assert "綠色帶" not in commands.draw_text(report)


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
