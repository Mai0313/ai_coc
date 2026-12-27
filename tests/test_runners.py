"""The loops under `ui/`, with the emulator and the parsers taken out.

Every runner here is built on a real `AdbController` with no device behind
it, and the taps, captures and parser answers are patched at the module the
runner reads them through. What is left is the runner's own decisions: which
tap follows which reading, and what each report says.
"""

from __future__ import annotations

import math
from pathlib import Path
import tempfile
import unittest
import itertools
from unittest.mock import MagicMock, patch

import pytest

from ai_coc import plans
from ai_coc.ui import clan as clan_ui
from ai_coc.ui import world as world_ui
from ai_coc.ui import attack, plates, upkeep
from ai_coc.ui import runner as shared
from ai_coc.models import (
    FrameLog,
    BattleRow,
    LootOffer,
    ScoutView,
    AttackPlan,
    AttackStep,
    CartReport,
    GameDialog,
    AdbEndpoint,
    ScreenPoint,
    AttackReport,
    VillageStock,
    DisplayTarget,
    GeminiSetting,
    LootThresholds,
    ResourceBubble,
    StorageCapacity,
)
from ai_coc.ui.clan import ClanRunner
from ai_coc.constants import COC_PACKAGE
from ai_coc.ui.attack import (
    CARD_ROW_Y,
    END_BATTLE,
    NIGHT_FIND,
    HERO_SETTLE,
    LINE_POINTS,
    DEPLOY_LINES,
    HOME_ATTEMPTS,
    SCREEN_CENTRE,
    SEARCH_CANCEL,
    DROPS_PER_PASS,
    AttackRunner,
    onto_line,
    deploy_line,
    deploy_candidates,
)
from ai_coc.ui.runner import GameRunner, ScreenRunner, SessionTakenError
from ai_coc.ui.upkeep import UpkeepRunner
from ai_coc.adapters.ai import GeminiClient
from ai_coc.adapters.adb import PNG_MAGIC, AdbController, AdbControlError
from ai_coc.parsers.frame import open_frame

FRAMES = Path(__file__).parent / "frames"
DISPLAY = DisplayTarget(logical_id="1", physical_id="2")
STOCK = VillageStock(gold=9_000_000, elixir=9_000_000, dark=100_000)
THRESHOLDS = LootThresholds(min_gold=500_000)
POOR = ScoutView(loot=LootOffer(gold=70_000, elixir=50_000, dark=100), can_skip=True)
RICH = ScoutView(loot=LootOffer(gold=900_000, elixir=800_000, dark=9_000), can_skip=True)
FORCED = ScoutView(loot=POOR.loot, can_skip=False)


def _adb() -> AdbController:
    return AdbController(endpoint=AdbEndpoint(port=16384))


def _step(
    act: str, *points: tuple[float, float], who: str = "unknown", seconds: int = 0
) -> AttackStep:
    return AttackStep(
        act=act, who=who, at=[ScreenPoint(x_pct=x, y_pct=y) for x, y in points], seconds=seconds
    )


class FrameTests(unittest.TestCase):
    """Every capture is recorded where it passes, under `--debug` and only then."""

    def _recording(self, *, recording: bool = True) -> AdbController:
        """A controller recording into a directory of the test's own, whose device answers a PNG."""
        device = MagicMock()
        device.shell.return_value = PNG_MAGIC
        self.enterContext(patch.object(AdbController, "connect", return_value=device))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        return AdbController(
            endpoint=AdbEndpoint(port=16384),
            frames=FrameLog(directory=folder / "frames", recording=recording),
        )

    def _kept(self, adb: AdbController) -> list[str]:
        assert adb.frames is not None
        return sorted(path.name for path in adb.frames.directory.glob("*.png"))

    def test_a_recorded_frame_is_named_in_the_log(self) -> None:
        """So the lines around it say what was read off it."""
        adb = self._recording()
        with self.assertLogs("ai_coc.models") as logs:
            ScreenRunner(adb=adb, display=DISPLAY)._frame("scout")
        assert self._kept(adb) == ["0001_scout.png"]
        assert logs.output == ["INFO:ai_coc.models:Saved frame 0001_scout.png"]

    def test_an_unrecorded_frame_is_neither_kept_nor_named(self) -> None:
        adb = self._recording(recording=False)
        with self.assertNoLogs("ai_coc.models"):
            ScreenRunner(adb=adb, display=DISPLAY)._frame("scout")
        assert self._kept(adb) == []

    def test_a_capture_no_runner_takes_is_recorded_too(self) -> None:
        """The crossing and the loot cart capture outside any runner, and kept nothing."""
        for recording, kept in ((True, ["0001_uncover.png"]), (False, [])):
            adb = self._recording(recording=recording)
            with patch.object(world_ui, "current_world", return_value="day"):
                world_ui.uncovered(adb, DISPLAY)
            assert self._kept(adb) == kept, recording

    def test_the_numbering_runs_across_the_whole_run(self) -> None:
        """One sequence, whichever runner or call site took the capture."""
        adb = self._recording()
        ScreenRunner(adb=adb, display=DISPLAY)._frame("home")
        with patch.object(world_ui, "current_world", return_value="day"):
            world_ui.uncovered(adb, DISPLAY)
        ScreenRunner(adb=adb, display=DISPLAY)._frame("stock")
        assert self._kept(adb) == ["0001_home.png", "0002_uncover.png", "0003_stock.png"]


class ReadStoragesTests(unittest.TestCase):
    """One capture, and which reader it goes to depends on which village it caught."""

    def _read(
        self, seen: str | None, day: VillageStock | None = STOCK
    ) -> tuple[object, object, object, MagicMock, MagicMock, MagicMock]:
        runner = ScreenRunner(adb=_adb(), display=DISPLAY)
        night = VillageStock(gold=2, elixir=2, dark=0)
        with (
            patch.object(ScreenRunner, "_frame", return_value=b""),
            patch.object(shared, "current_world", return_value=seen),
            patch.object(shared, "read_stock", return_value=day) as day_reader,
            patch.object(shared, "read_builder_stock", return_value=night) as night_reader,
            patch.object(shared, "read_gems", return_value=5708) as gem_reader,
        ):
            world, held, gems = runner.read_storages()
        return world, held, gems, day_reader, night_reader, gem_reader

    def test_the_builder_base_goes_to_its_own_reader(self) -> None:
        """`read_stock` reports that village's gems bar as dark elixir — 10 152 gems as 10 152."""
        world, held, gems, day_reader, night_reader, gem_reader = self._read("night")
        assert (world, held, gems) == ("night", VillageStock(gold=2, elixir=2, dark=0), 5708)
        day_reader.assert_not_called()
        night_reader.assert_called_once()
        assert gem_reader.call_args.args[1] == "night"

    def test_the_home_village_goes_to_the_three_row_reader(self) -> None:
        world, held, gems, day_reader, night_reader, gem_reader = self._read("day")
        assert (world, held, gems) == ("day", STOCK, 5708)
        night_reader.assert_not_called()
        day_reader.assert_called_once()
        assert gem_reader.call_args.args[1] == "day"

    def test_the_gems_are_read_only_where_the_storages_read(self) -> None:
        """A storage tooltip draws its own figures over the gems row while the village still reads."""
        world, held, gems, _, _, gem_reader = self._read("day", day=None)
        assert (world, held, gems) == ("day", None, None)
        gem_reader.assert_not_called()

    def test_a_frame_that_is_no_village_asks_neither_reader(self) -> None:
        """A different answer from a village whose bars this frame could not resolve."""
        world, held, gems, day_reader, night_reader, gem_reader = self._read(None)
        assert (world, held, gems) == (None, None, None)
        day_reader.assert_not_called()
        night_reader.assert_not_called()
        gem_reader.assert_not_called()


class HomeCoverTests(unittest.TestCase):
    """What stands between a loop and the village, and how each is cleared."""

    def _runner(self) -> GameRunner:
        return GameRunner(adb=_adb(), display=DISPLAY)

    def test_the_games_own_buttons_are_not_the_map(self) -> None:
        """A tap there opens a window rather than a building, the shield's shop page among them."""
        points = [(85, 100), (1265, 140), (1347, 296), (1515, 450), (85, 470), (580, 95)]
        # The avatar, the storage bars, the shield's +, 商店 and the chat; the
        # top of the map is clear now that the plate row is gone.
        assert [point for point in points if not shared.on_hud(point)] == [(580, 95)]

    def test_a_dialog_over_the_village_is_answered_with_cancel(self) -> None:
        runner = self._runner()
        dialog = GameDialog(confirm=(973, 562), cancel=(623, 572))
        with (
            patch.object(shared.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(shared, "loading_screen", return_value=False),
            # A frame for the dialog, one for the camera being put back, and one
            # for the village that then reads.
            patch.object(shared, "game_dialog", side_effect=[dialog, None, None]),
            patch.object(shared, "build_panel_open", return_value=False),
            patch.object(shared, "topup_ad", return_value=False),
            patch.object(shared, "reward_chest", return_value=0),
            patch.object(shared, "star_claim", return_value=False),
            patch.object(shared, "home_search", return_value=False),
            patch.object(shared, "current_world", return_value="day"),
            patch.object(shared, "read_stock", return_value=STOCK),
            patch.object(GameRunner, "_settle_zoom"),
            patch.object(runner, "_tap") as tapped,
        ):
            assert runner._home() == STOCK
        tapped.assert_called_once_with(dialog.cancel)

    def test_the_build_panel_over_the_village_is_shut_with_its_own_x(self) -> None:
        """`back` leaves it up, and it covers the right of the map."""
        runner = self._runner()
        with (
            patch.object(shared.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(shared, "loading_screen", return_value=False),
            patch.object(shared, "game_dialog", return_value=None),
            patch.object(shared, "build_panel_open", side_effect=[True, False, False]),
            patch.object(shared, "topup_ad", return_value=False),
            patch.object(shared, "reward_chest", return_value=0),
            patch.object(shared, "star_claim", return_value=False),
            patch.object(shared, "home_search", return_value=False),
            patch.object(shared, "current_world", return_value="day"),
            patch.object(shared, "read_stock", return_value=STOCK),
            patch.object(GameRunner, "_settle_zoom"),
            patch.object(runner, "_tap") as tapped,
            patch.object(AdbController, "back") as backed,
        ):
            assert runner._home() == STOCK
        tapped.assert_called_once_with(shared.PANEL_CLOSE)
        backed.assert_not_called()

    def test_ldplayers_topup_promotion_is_closed_by_its_x(self) -> None:
        """A restart out of a dropped session can bring it up, and it sells for real money."""
        runner = self._runner()
        with (
            patch.object(shared.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(shared, "loading_screen", return_value=False),
            patch.object(shared, "game_dialog", return_value=None),
            patch.object(shared, "topup_ad", side_effect=[True, False, False]),
            patch.object(shared, "build_panel_open", return_value=False),
            patch.object(shared, "reward_chest", return_value=0),
            patch.object(shared, "star_claim", return_value=False),
            patch.object(shared, "home_search", return_value=False),
            patch.object(shared, "current_world", return_value="day"),
            patch.object(shared, "read_stock", return_value=STOCK),
            patch.object(GameRunner, "_settle_zoom"),
            patch.object(runner, "_tap") as tapped,
            patch.object(AdbController, "back") as backed,
        ):
            assert runner._home() == STOCK
        tapped.assert_called_once_with(shared.TOPUP_CLOSE)
        backed.assert_not_called()

    def test_a_reward_chest_over_the_village_is_tapped_open(self) -> None:
        """`back` does nothing to it."""
        runner = self._runner()
        with (
            patch.object(shared.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(shared, "loading_screen", return_value=False),
            patch.object(shared, "game_dialog", return_value=None),
            patch.object(shared, "build_panel_open", return_value=False),
            patch.object(shared, "topup_ad", return_value=False),
            patch.object(shared, "reward_chest", side_effect=[4, 0, 0]),
            patch.object(shared, "star_claim", return_value=False),
            patch.object(shared, "home_search", return_value=False),
            patch.object(shared, "open_chest") as opened,
            patch.object(shared, "current_world", return_value="day"),
            patch.object(shared, "read_stock", return_value=STOCK),
            patch.object(GameRunner, "_settle_zoom"),
            patch.object(AdbController, "back") as backed,
        ):
            assert runner._home() == STOCK
        opened.assert_called_once()
        backed.assert_not_called()

    def test_the_star_bonus_sheet_over_the_village_is_claimed(self) -> None:
        runner = self._runner()
        sheet = (FRAMES / "star_claim.png").read_bytes()
        with (
            patch.object(shared.time, "sleep"),
            patch.object(shared, "claim_star_bonus") as claimed,
        ):
            assert runner._cleared(sheet)
        claimed.assert_called_once_with(runner.adb, runner.display)

    def test_the_first_village_a_loop_sees_settles_the_scale_and_the_position(self) -> None:
        """Two separate things, and the second one was missing.

        The far zoom was documented as centring the village as well, so every
        loop below this line aimed its taps at a map whose position nothing had
        actually settled — measured, a pinch at a camera shoved off centre moves
        the view by (0, 0). Parking runs it into a corner where it clamps, which
        three runs from three scattered starts agreed on to the pixel.
        """
        runner = self._runner()
        with (
            patch.object(shared.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(shared, "loading_screen", return_value=False),
            patch.object(shared, "game_dialog", return_value=None),
            patch.object(shared, "build_panel_open", return_value=False),
            patch.object(shared, "topup_ad", return_value=False),
            patch.object(shared, "reward_chest", return_value=0),
            patch.object(shared, "star_claim", return_value=False),
            patch.object(shared, "home_search", return_value=False),
            patch.object(shared, "current_world", return_value="day"),
            patch.object(shared, "read_stock", return_value=STOCK),
            patch.object(shared, "park_camera") as parked,
        ):
            assert runner._home() == STOCK
            # Once per run, hung off the first frame `current_world` names as a
            # village — before the storages are read rather than after, since a
            # camera bad enough to hide them is exactly the one this fixes. A
            # second call is the same loop still going rather than a new one.
            assert runner._home() == STOCK
        # One call for both, because the pinch is the park's own first act: its
        # walk can only be read at the far zoom, so it stopped trusting callers
        # to have got there. The village comes off `current_world`, which named
        # this one day; a frame it cannot place is not parked at all.
        parked.assert_called_once_with(runner.adb, runner.display, "day")

    def test_a_game_that_left_the_screen_is_pressed_at_no_more(self) -> None:
        """LDPlayer's launcher in its place reads as a dropped session, whose re-login would tap it and restart the game."""
        runner = self._runner()
        launcher = (FRAMES / "ldplayer_launcher.png").read_bytes()
        assert shared.idle_disconnected(launcher)
        with (
            patch.object(shared.time, "sleep"),
            patch.object(runner, "_frame", return_value=launcher) as looked,
            patch.object(AdbController, "in_front", return_value=False),
            patch.object(AdbController, "back") as backed,
            patch.object(AdbController, "tap") as tapped,
            patch.object(AdbController, "stop_app") as stopped,
        ):
            assert runner._home() is None
        looked.assert_not_called()
        backed.assert_not_called()
        tapped.assert_not_called()
        stopped.assert_not_called()

    def test_restarting_the_game_resolves_the_display_again(self) -> None:
        """MuMu opens the game on a display of its own choosing."""
        adb = MagicMock()
        fresh = DisplayTarget(logical_id="3", physical_id="4")
        adb.display_for.return_value = fresh
        with patch.object(shared.time, "sleep"):
            assert shared.restart_game(adb, DISPLAY) == fresh
            adb.display_for.side_effect = AdbControlError("not yet")
            assert shared.restart_game(adb, DISPLAY) == DISPLAY
        adb.stop_app.assert_called_with(COC_PACKAGE)
        adb.launch_app.assert_called_with(COC_PACKAGE)

    def test_a_dropped_session_is_logged_in_through_its_own_button(self) -> None:
        """A restart can bring LDPlayer's 儲值 promotion up; a tap keeps the game running."""
        adb = MagicMock()
        with (
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(shared.time, "sleep"),
        ):
            assert shared.relogin(adb, DISPLAY) == DISPLAY
        adb.tap.assert_called_once_with(*shared.RELOGIN_BUTTON, DISPLAY)
        adb.stop_app.assert_not_called()

    def test_a_button_that_did_not_clear_the_dialog_falls_back_on_a_restart(self) -> None:
        adb = MagicMock()
        fresh = DisplayTarget(logical_id="3", physical_id="4")
        adb.display_for.return_value = fresh
        with (
            patch.object(shared, "idle_disconnected", return_value=True),
            patch.object(shared, "session_taken", return_value=False),
            patch.object(shared.time, "sleep"),
        ):
            assert shared.relogin(adb, DISPLAY) == fresh
        adb.stop_app.assert_called_with(COC_PACKAGE)

    def test_a_login_elsewhere_during_the_wait_is_not_restarted_over(self) -> None:
        """The tap's own login logs the phone out, and the player can log straight back in."""
        adb = MagicMock()
        adb.screenshot.return_value = (FRAMES / "session_taken_battle.png").read_bytes()
        with patch.object(shared.time, "sleep"), pytest.raises(SessionTakenError):
            shared.relogin(adb, DISPLAY)
        adb.stop_app.assert_not_called()

    def test_the_button_is_where_both_dialogs_write_it(self) -> None:
        x, y = shared.RELOGIN_BUTTON
        for name in ("idle_dialog", "connection_lost"):
            image = open_frame((FRAMES / f"{name}.png").read_bytes())
            ink = [x0 for x0 in range(x - 30, x + 30) if min(image.getpixel((x0, y))) > 170]
            assert ink, name


class ClanRunnerTests(unittest.TestCase):
    def _runner(self, **fields: object) -> ClanRunner:
        return ClanRunner(adb=_adb(), display=DISPLAY, **fields)

    def _donate(
        self,
        runner: ClanRunner,
        button: tuple[int, int] | None,
        panel: bool = True,
        cards: list[list[tuple[int, int]]] | None = None,
        moved: int = 5000,
    ) -> tuple[object, MagicMock]:
        with (
            patch.object(clan_ui.time, "sleep"),
            patch.object(runner, "_home", return_value=STOCK),
            patch.object(runner, "_after_tap", return_value=b"panel"),
            patch.object(runner, "_frame", return_value=b"after"),
            patch.object(runner, "_tap"),
            patch.object(clan_ui, "reinforce_button", return_value=button),
            patch.object(clan_ui, "donation_panel", return_value=panel),
            patch.object(clan_ui, "chat_open", return_value=True),
            patch.object(clan_ui, "current_world", return_value="day"),
            patch.object(clan_ui, "donatable_cards", side_effect=cards or [[]]),
            patch.object(clan_ui, "panel_difference", return_value=moved),
            patch.object(AdbController, "back") as back,
        ):
            return runner.donate(), back

    def _leave(self, world: list[str | None], chat: list[bool]) -> MagicMock:
        """`back` presses on the way out, given what each look on the way finds."""
        runner = self._runner()
        with (
            patch.object(clan_ui.time, "sleep"),
            patch.object(runner, "_frame", return_value=b"frame"),
            patch.object(clan_ui, "current_world", side_effect=world),
            patch.object(clan_ui, "chat_open", side_effect=chat),
            patch.object(AdbController, "back") as back,
        ):
            runner._leave()
        return back

    def test_nobody_asking_costs_a_look_and_the_way_back_out(self) -> None:
        report, back = self._donate(self._runner(), button=None)
        assert report.outcome == "nobody_asking"
        assert report.gifts == []
        assert back.called

    def test_the_chat_alone_takes_one_back(self) -> None:
        """The village still reads beside the chat, and a second `back` would
        land on it and raise 確定退出遊戲嗎.
        """
        assert self._leave(world=["day", "day"], chat=[True, False]).call_count == 1

    def test_the_panel_and_the_chat_behind_it_take_one_back_each(self) -> None:
        """The panel hides the village, so it is closed without being recognised."""
        assert self._leave(world=[None, "day"], chat=[True]).call_count == 2

    def test_nothing_left_up_takes_no_back(self) -> None:
        assert self._leave(world=["day"], chat=[False]).call_count == 0

    def test_a_panel_that_did_not_open_gives_nothing(self) -> None:
        report, _ = self._donate(self._runner(), button=(477, 440), panel=False)
        assert report.outcome == "panel_shut"

    def test_a_dry_run_counts_what_it_could_give_and_gives_none_of_it(self) -> None:
        report, _ = self._donate(
            self._runner(dry_run=True), button=(477, 440), cards=[[(700, 300), (814, 300)]]
        )
        assert (report.offered, report.gifts) == (2, [])
        # Its own outcome rather than `nothing_given`, which is a run that meant
        # to give and could not.
        assert report.outcome == "dry_run"

    def test_gifts_are_given_leftmost_first_until_the_cards_run_out(self) -> None:
        report, _ = self._donate(
            self._runner(), button=(477, 440), cards=[[(700, 300), (814, 300)], [(814, 300)], []]
        )
        assert report.gifts == [(700, 300), (814, 300)]
        assert report.outcome == "donated"

    def test_a_tap_the_panel_did_not_answer_ends_the_giving(self) -> None:
        """The cards themselves cannot say a gift landed, so the panel repainting is the evidence."""
        report, _ = self._donate(
            self._runner(), button=(477, 440), cards=[[(700, 300)], [(700, 300)]], moved=0
        )
        assert report.gifts == []
        assert report.outcome == "nothing_given"

    def test_the_round_limit_holds(self) -> None:
        report, _ = self._donate(
            self._runner(rounds=1), button=(477, 440), cards=[[(700, 300)], [(700, 300)]]
        )
        assert report.gifts == [(700, 300)]

    def test_a_village_that_cannot_be_reached_donates_nothing(self) -> None:
        runner = self._runner()
        with patch.object(runner, "_home", return_value=None):
            report = runner.donate()
        assert report.outcome == "no_village"


class CollectTests(unittest.TestCase):
    def _runner(self) -> UpkeepRunner:
        return UpkeepRunner(adb=_adb(), display=DISPLAY)

    def _collect(
        self, homes: list[VillageStock | None], markers: list[list[ResourceBubble]]
    ) -> tuple[object, MagicMock, MagicMock]:
        runner = self._runner()
        with (
            patch.object(upkeep.time, "sleep"),
            patch.object(runner, "_home", side_effect=homes),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(upkeep, "collect_bubbles", side_effect=markers),
            patch.object(AdbController, "tap_many") as tapped,
            patch.object(AdbController, "swipe") as swiped,
        ):
            return runner.collect(), tapped, swiped

    def test_one_marker_of_each_resource_is_tapped_and_the_gain_comes_off_the_bars(self) -> None:
        """A tap collects every collector of its kind, so a second tap of the
        same kind would land on whatever stands under a marker already gone.
        """
        coin = ResourceBubble(resource="gold", point=(1000, 300))
        drop = ResourceBubble(resource="elixir", point=(1100, 320))
        other = ResourceBubble(resource="elixir", point=(1200, 340))
        before = VillageStock(gold=100, elixir=100, dark=100)
        after = VillageStock(gold=150, elixir=130, dark=100)
        report, tapped, _ = self._collect(
            [before, after, after, after], [[coin, drop, other], [], []]
        )
        assert tapped.call_args_list[0].args[0] == [(1000, 300), (1100, 320)]
        assert (report.markers, report.gold, report.elixir, report.dark) == (3, 50, 30, 0)
        assert report.outcome == "collected"

    def test_markers_that_are_still_standing_end_the_passes(self) -> None:
        """A full storage takes none of what it is handed, so the marker never leaves."""
        coin = ResourceBubble(resource="gold", point=(1000, 300))
        report, tapped, _ = self._collect([STOCK] * 4, [[coin], [coin], [coin]])
        assert tapped.call_count == 1
        assert report.markers == 1

    def test_nothing_waiting_is_said_rather_than_reported_as_a_haul(self) -> None:
        report, tapped, _ = self._collect([STOCK, STOCK, STOCK], [[], []])
        tapped.assert_not_called()
        assert report.outcome == "nothing_to_collect"

    def test_the_corner_the_park_hid_is_dragged_into_view_and_collected(self) -> None:
        """Measured 2026-09-26: the parked camera put a corner of collectors under
        the storage bars, and a pass there found none of the six markers on screen.
        """
        drill = ResourceBubble(resource="dark", point=(957, 339))
        report, tapped, swiped = self._collect([STOCK, STOCK, STOCK, STOCK], [[], [drill], []])
        swiped.assert_called_once()
        assert swiped.call_args.args[:2] == upkeep.FAR_CORNER_SWIPE
        assert tapped.call_args_list[0].args[0] == [(957, 339)]
        assert report.outcome == "collected"

    def test_a_village_lost_after_the_taps_still_reports_them(self) -> None:
        """Measured, a run walked into the idle-disconnect dialog between two passes."""
        coin = ResourceBubble(resource="gold", point=(1000, 300))
        # Read once before, at the top of the second pass, before the drag, and after.
        report, _, swiped = self._collect([STOCK, None, None, None], [[coin]])
        swiped.assert_not_called()
        assert report.markers == 1
        assert report.outcome == "stock_unread"


class SpellOutTests(unittest.TestCase):
    def test_a_countdown_is_spelt_the_way_the_game_writes_it(self) -> None:
        assert shared.spell_out(90_000) == "1 天 1 小時"
        assert shared.spell_out(3_660) == "1 小時 1 分鐘"
        assert shared.spell_out(120) == "2 分鐘"


class OpenAttackMenuTests(unittest.TestCase):
    """One method for both villages, differing only in which menu it trusts."""

    def _open(
        self, world: str | None, worlds: list[str | None], **screens: object
    ) -> tuple[bytes | None, dict[str, MagicMock]]:
        """Open the menu against canned readings.

        `screens` is what each frame reads as beyond the village: `day_menu` and
        `night_menu` for the two menu readers, `idle` and `result` for the dialog
        and the result screen, each a list consumed a frame at a time.
        """
        runner = AttackRunner(
            adb=_adb(), display=DISPLAY, world=world, thresholds=LootThresholds()
        )
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b"home"),
            # The loading wait captures straight off the emulator rather than
            # through `_frame`, so a recorded run is not left holding hundreds
            # of copies of the same bar.
            patch.object(AdbController, "screenshot", return_value=b"home"),
            patch.object(
                attack, "idle_disconnected", side_effect=screens.get("idle") or [False] * 20
            ),
            patch.object(attack, "refuse_taken", side_effect=screens.get("taken")),
            patch.object(
                attack, "loading_screen", side_effect=screens.get("loading") or [False] * 20
            ),
            patch.object(attack, "battle_over", side_effect=screens.get("result") or [False] * 20),
            patch.object(attack, "current_world", side_effect=worlds),
            patch.object(attack, "uncovered") as cleared,
            patch.object(attack, "relogin", return_value=DISPLAY) as restarted,
            patch.object(runner, "_settle_ceilings") as ceilings,
            patch.object(
                runner, "_visit_cart", side_effect=screens.get("trip") or (lambda home: home)
            ) as visited,
            patch.object(runner, "_leave_result") as left,
            patch.object(runner, "_tap") as tapped,
            patch.object(attack, "attack_menu_open", return_value=screens.get("day_menu", True)),
            patch.object(runner, "_note_stars_reset"),
            patch.object(
                attack, "night_attack_menu", return_value=screens.get("night_menu", True)
            ),
        ):
            order = MagicMock()
            order.attach_mock(visited, "visit")
            order.attach_mock(tapped, "tap")
            got = runner._open_attack_menu()
        return got, {
            "order": order,
            "cleared": cleared,
            "restarted": restarted,
            "ceilings": ceilings,
            "visited": visited,
            "left": left,
            "tapped": tapped,
            "runner": runner,
        }

    def test_the_ordinary_case_reads_the_ceilings_once_and_taps_attack(self) -> None:
        got, seen = self._open("day", ["day"])
        assert got == b"home"
        seen["ceilings"].assert_called_once()
        seen["tapped"].assert_called_once_with(attack.HOME_ATTACK)

    def test_the_cart_is_looked_in_before_the_attack_tap(self) -> None:
        """The cart is a place on the map, and past the 攻擊 tap the dialog is over it."""
        _, seen = self._open("night", ["night"])
        seen["visited"].assert_called_once_with(b"home")
        assert [name for name, *_ in seen["order"].mock_calls] == ["visit", "tap"]

    def test_the_village_comes_back_as_the_cart_trip_left_it(self) -> None:
        """`_stood_down` reads the storages off this frame, and the trip just paid into them."""
        got, _ = self._open("night", ["night"], trip=lambda home: b"after the payout")
        assert got == b"after the payout"

    def test_the_other_village_ends_the_round_rather_than_being_sailed_to(self) -> None:
        """Nothing here sails; crossing is `ai_coc world --day` / `--night`, which the module does not even import."""
        assert not hasattr(attack, "cross")
        got, seen = self._open("day", ["night", "night"])
        assert got is None
        assert seen["runner"]._stuck == "other_village"
        seen["tapped"].assert_not_called()

    def test_one_reading_of_the_other_village_is_not_enough_to_end_a_series(self) -> None:
        got, seen = self._open("day", ["night", "day"])
        assert got == b"home"
        seen["tapped"].assert_called_once_with(attack.HOME_ATTACK)

    def test_a_runner_with_no_village_named_plays_the_one_it_finds(self) -> None:
        """The game reopens on the village it was closed on, and that is the one played."""
        got, seen = self._open(None, [None, "night"], day_menu=False)
        assert got == b"home"
        assert seen["runner"].world == "night"
        seen["cleared"].assert_called_once()

    def test_a_round_with_no_village_named_opens_the_menu_before_it_picks_a_side(self) -> None:
        """Which round to play is only known once a village has been read."""
        runner = AttackRunner(adb=_adb(), display=DISPLAY, world=None, thresholds=LootThresholds())

        def opened() -> bytes:
            runner.world = "night"
            return b"home"

        with (
            patch.object(runner, "_open_attack_menu", side_effect=opened) as menu,
            patch.object(
                runner, "_run_night", return_value=AttackReport(world="night", outcome="deployed")
            ) as night,
            patch.object(runner, "_run_day") as day,
        ):
            assert runner.run().outcome == "deployed"
        menu.assert_called_once_with()
        night.assert_called_once_with(b"home")
        day.assert_not_called()

    def test_the_configured_plan_is_the_one_for_the_village_it_finds(self) -> None:
        both = {"day": plans.default_day(), "night": plans.default_night()}
        for here, plan in both.items():
            runner = AttackRunner(
                adb=_adb(), display=DISPLAY, world=None, thresholds=LootThresholds(), settled=both
            )
            assert not runner._elsewhere(here)
            assert runner.plan == plan, here
            # Read once: the series keeps its village, and a round on the other one ends it.
            assert runner._elsewhere("night" if here == "day" else "day")
            assert runner.plan == plan, here

    def test_a_round_that_never_read_a_village_says_neither(self) -> None:
        runner = AttackRunner(adb=_adb(), display=DISPLAY, world=None, thresholds=LootThresholds())
        with patch.object(runner, "_open_attack_menu", return_value=None):
            report = runner.run()
        assert (report.world, report.outcome) == (None, "no_attack_menu")

    def test_a_popup_is_pressed_away_and_a_dropped_session_restarted(self) -> None:
        got, seen = self._open("day", [None, "day"])
        assert got == b"home"
        seen["cleared"].assert_called_once()
        got, seen = self._open("day", ["day"], idle=[True, False])
        assert got == b"home"
        seen["restarted"].assert_called_once()

    def test_a_result_screen_left_up_is_left_first(self) -> None:
        got, seen = self._open("day", ["day"], result=[True, False])
        assert got == b"home"
        seen["left"].assert_called_once()

    def test_a_menu_that_never_opens_gives_up_after_its_attempts(self) -> None:
        got, seen = self._open("day", ["day"] * HOME_ATTEMPTS, day_menu=False)
        assert got is None
        assert seen["tapped"].call_count == HOME_ATTEMPTS

    def test_a_loading_screen_is_waited_out_and_the_round_then_goes_on(self) -> None:
        """The wait reads the screen itself, so the third answer is the attempt after it."""
        got, seen = self._open("day", ["day"], loading=[True, False, False])
        assert got == b"home"
        assert seen["runner"]._stuck is None
        seen["cleared"].assert_not_called()
        seen["restarted"].assert_not_called()

    def test_a_loading_screen_that_comes_back_ends_the_round_naming_the_server(self) -> None:
        """One wait per load: a game that loaded and dropped back is a server not staying up."""
        got, seen = self._open("day", [], loading=[True, False, True])
        assert got is None
        assert seen["runner"]._stuck == "server_flapping"
        seen["tapped"].assert_not_called()

    def test_a_restart_boots_through_the_loading_screen_and_that_is_a_fresh_wait(self) -> None:
        """A wait that ended on the dropped-session dialog is answered with a login.

        When `relogin` had to restart, it returns before the village paints,
        so the frame after it is 正在載入 again — a new load, not a loaded game
        dropped back, and refusing it there ended the round with a message
        about a server that had in fact just come back.
        """
        got, seen = self._open(
            "day",
            ["day"],
            idle=[False, True, False, False],
            loading=[True, False, True, False, False],
        )
        assert got == b"home"
        assert seen["runner"]._stuck is None
        seen["restarted"].assert_called_once()

    def test_another_device_logging_in_is_refused_before_the_restart(self) -> None:
        """The same sheet as a dropped session, whose restart would log the player out."""
        with pytest.raises(SessionTakenError):
            self._open("day", [], idle=[True], taken=SessionTakenError("taken"))


class WaitOutLoadingTests(unittest.TestCase):
    """Sitting on 正在載入 without tapping, restarting or pressing at it."""

    def _wait(
        self, reads: list[bool], stop: bool = False, again: bool = False
    ) -> tuple[bool, AttackRunner, MagicMock]:
        runner = AttackRunner(
            adb=_adb(),
            display=DISPLAY,
            world="day",
            thresholds=LootThresholds(),
            should_stop=lambda: stop,
        )
        with (
            patch.object(attack.time, "sleep") as slept,
            patch.object(attack, "loading_screen", side_effect=reads),
            patch.object(AdbController, "screenshot", return_value=b"") as shot,
            patch.object(AdbController, "tap"),
            patch.object(AdbController, "back") as back,
        ):
            went = runner._wait_out_loading(again)
        assert back.call_count == 0
        shot.slept = slept
        return went, runner, shot

    def test_the_wait_ends_when_the_screen_changes(self) -> None:
        went, runner, shot = self._wait([True, True, False])
        assert went
        assert runner._stuck is None
        assert shot.call_count == 3
        assert shot.slept.call_count == 3

    def test_patience_running_out_names_the_server(self) -> None:
        with patch.object(attack, "SERVER_POLLS", 3):
            went, runner, shot = self._wait([True] * 3)
        assert not went
        assert runner._stuck == "server_loading"
        assert shot.call_count == 3

    def test_a_stop_ends_the_wait_and_says_so_rather_than_blaming_the_server(self) -> None:
        went, runner, shot = self._wait([], stop=True)
        assert not went
        assert runner._stuck == "stopped"
        assert shot.call_count == 0

    def test_a_second_wait_in_one_round_is_refused_without_a_capture(self) -> None:
        went, runner, shot = self._wait([], again=True)
        assert not went
        assert runner._stuck == "server_flapping"
        assert shot.call_count == 0

    def test_the_reason_reaches_the_report_on_both_villages(self) -> None:
        """A server that never answered is not a round that could not find a menu.

        Both villages take the same two exits, and the one the wait names has to
        survive onto the report — it is the only place a farming session can
        tell an outage from a screen the round was simply lost on.
        """
        for world in ("day", "night"):
            runner = AttackRunner(
                adb=_adb(), display=DISPLAY, world=world, thresholds=LootThresholds()
            )
            with patch.object(AttackRunner, "_open_attack_menu", return_value=None):
                assert runner.run().outcome == "no_attack_menu"
                runner._stuck = "server_loading"
                assert runner.run().outcome == "server_loading"


class StoodDownTests(unittest.TestCase):
    def _runner(self, world: str) -> AttackRunner:
        runner = AttackRunner(
            adb=_adb(), display=DISPLAY, world=world, thresholds=LootThresholds(), stop_at=90
        )
        runner._capacity = StorageCapacity(
            gold=100, elixir=100, dark=100 if world == "day" else None
        )
        return runner

    def test_a_full_home_village_stands_the_run_down_naming_all_three(self) -> None:
        runner = self._runner("day")
        with (
            patch.object(
                attack, "read_stock", return_value=VillageStock(gold=95, elixir=95, dark=95)
            ),
            patch.object(AdbController, "back") as back,
        ):
            report = runner._stood_down(b"")
        assert report is not None
        assert (report.world, report.outcome, report.stock_full) == ("day", "stock_full", True)
        back.assert_called_once()

    def test_a_full_builder_base_reads_its_own_two_rows(self) -> None:
        runner = self._runner("night")
        runner._cart = CartReport(outcome="locked_holding", held=1_500_000, capacity=1_600_000)
        with (
            patch.object(
                attack, "read_builder_stock", return_value=VillageStock(gold=95, elixir=95, dark=0)
            ),
            patch.object(AdbController, "back"),
        ):
            report = runner._stood_down(b"")
        assert report is not None
        assert (report.world, report.outcome) == ("night", "stock_full")

    def test_a_village_short_of_the_line_or_unreadable_carries_on(self) -> None:
        runner = self._runner("day")
        with patch.object(
            attack, "read_stock", return_value=VillageStock(gold=10, elixir=95, dark=95)
        ):
            assert runner._stood_down(b"") is None
        with patch.object(attack, "read_stock", return_value=None):
            assert runner._stood_down(b"") is None


class FreedSlotTests(unittest.TestCase):
    """`--until-idle`: an idle builder or research slot ends the series, read off the frame the storages are."""

    SHORT = VillageStock(gold=10, elixir=95, dark=95)
    FULL = VillageStock(gold=95, elixir=95, dark=95)

    def _runner(
        self, world: str = "day", until_idle: tuple[str, ...] = ("builder", "lab")
    ) -> AttackRunner:
        runner = AttackRunner(
            adb=_adb(),
            display=DISPLAY,
            world=world,
            thresholds=LootThresholds(),
            stop_at=90,
            until_idle=list(until_idle),
        )
        runner._capacity = StorageCapacity(gold=100, elixir=100, dark=100)
        return runner

    def _stood_down(self, runner: AttackRunner, frame: str, stock: VillageStock) -> str | None:
        png = (FRAMES / frame).read_bytes()
        with (
            patch.object(attack, "read_stock", return_value=stock),
            patch.object(AdbController, "back") as back,
        ):
            report = runner._stood_down(png)
        if report is None:
            back.assert_not_called()
            return None
        back.assert_called_once()
        return report.outcome

    @staticmethod
    def _counters(**counted: tuple[int, int]) -> MagicMock:
        """`plate_count` answering per role, since no recorded frame has an idle slot yet."""
        return MagicMock(side_effect=lambda png, role: counted[role])

    def test_an_idle_builder_stands_the_run_down_ahead_of_the_storages(self) -> None:
        """The answer the run waits for comes first, even on full storages."""
        runner = self._runner()
        for stock in (self.SHORT, self.FULL):
            with patch.object(attack, "plate_count", self._counters(builder=(1, 6), lab=(0, 2))):
                assert self._stood_down(runner, "hud_day.png", stock) == "builder_free"

    def test_the_builders_are_read_before_the_laboratory(self) -> None:
        """Builders 1/5 and laboratory 1/2 on one frame."""
        runner = self._runner()
        counted = self._counters(builder=(1, 5), lab=(1, 2))
        with patch.object(attack, "plate_count", counted):
            assert self._stood_down(runner, "hud_day.png", self.SHORT) == "builder_free"
        assert [call.args[1] for call in counted.call_args_list] == ["builder"]

    def test_an_idle_research_slot_stands_it_down_too(self) -> None:
        runner = self._runner()
        with patch.object(attack, "plate_count", side_effect=[(0, 5), (1, 2)]):
            assert self._stood_down(runner, "day_lab_panel.png", self.SHORT) == "lab_free"

    def test_a_run_watching_one_plate_never_reads_the_other(self) -> None:
        """An unused event research slot leaves the laboratory at 1/2 all day; a builder-only wait farms on."""
        runner = self._runner(until_idle=("builder",))
        with patch.object(attack, "plate_count", self._counters(builder=(1, 5), lab=(1, 2))):
            assert self._stood_down(runner, "hud_day.png", self.SHORT) == "builder_free"
        counted = self._counters(builder=(0, 5), lab=(1, 2))
        with patch.object(attack, "plate_count", counted):
            assert self._stood_down(runner, "hud_day.png", self.SHORT) is None
        counted.assert_called_once()
        runner = self._runner(until_idle=("lab",))
        with patch.object(attack, "plate_count", self._counters(builder=(1, 5), lab=(1, 2))):
            assert self._stood_down(runner, "hud_day.png", self.SHORT) == "lab_free"

    def test_busy_or_unread_plates_leave_it_to_the_storages(self) -> None:
        """0/6 and 0/2 on the frame; counters that will not read play the round."""
        runner = self._runner()
        assert self._stood_down(runner, "hud_day.png", self.SHORT) is None
        assert self._stood_down(runner, "hud_day.png", self.FULL) == "stock_full"
        with patch.object(attack, "plate_count", return_value=None):
            assert self._stood_down(runner, "hud_day.png", self.SHORT) is None
            assert self._stood_down(runner, "hud_day.png", self.FULL) == "stock_full"

    def test_the_storages_it_read_are_kept_for_the_round_s_journal_line(self) -> None:
        """Two rounds' readings apart is what the round between them brought home."""
        runner = self._runner(until_idle=())
        self._stood_down(runner, "hud_day.png", self.SHORT)
        assert runner.holding == self.SHORT

    def test_a_run_not_asked_to_watch_never_reads_the_plates(self) -> None:
        runner = self._runner(until_idle=())
        with patch.object(attack, "plate_count") as counted:
            assert self._stood_down(runner, "hud_day.png", self.SHORT) is None
        counted.assert_not_called()

    def test_the_builder_base_reports_its_own_village(self) -> None:
        runner = self._runner(world="night")
        with (
            patch.object(attack, "plate_count", return_value=(1, 3)),
            patch.object(AdbController, "back"),
        ):
            report = runner._stood_down(b"")
        assert report is not None
        assert (report.world, report.outcome) == ("night", "builder_free")


class NightCartTests(unittest.TestCase):
    """The builder base's cart as its third storage, which full storages there do not end."""

    FULL = VillageStock(gold=95, elixir=100, dark=0)

    def _runner(self) -> AttackRunner:
        runner = AttackRunner(
            adb=_adb(), display=DISPLAY, world="night", thresholds=LootThresholds(), stop_at=90
        )
        runner._capacity = StorageCapacity(gold=100, elixir=100)
        return runner

    def _stood_down(self, runner: AttackRunner, cart: CartReport | None) -> bool:
        """Whether a round with full storages and this cart stands the run down."""
        runner._cart = cart
        with (
            patch.object(attack, "read_builder_stock", return_value=self.FULL),
            patch.object(AdbController, "back"),
        ):
            return runner._stood_down(b"") is not None

    def test_full_storages_farm_on_while_the_cart_has_room(self) -> None:
        """Past a full 聖水 storage the game keeps paying into the cart, so a battle still banks."""
        runner = self._runner()
        assert not self._stood_down(
            runner, CartReport(outcome="locked_holding", held=1_000_000, capacity=1_600_000)
        )
        assert not self._stood_down(
            runner, CartReport(outcome="locked_empty", held=0, capacity=1_600_000)
        )

    def test_a_cart_past_the_same_share_stands_the_run_down(self) -> None:
        """One setting for every storage, the cart included, against its own written ceiling."""
        runner = self._runner()
        assert self._stood_down(
            runner, CartReport(outcome="locked_holding", held=1_440_000, capacity=1_600_000)
        )

    def test_a_trip_that_collected_has_made_room(self) -> None:
        """The storages took elixir out of it, so the cart was not the only place left."""
        runner = self._runner()
        assert not self._stood_down(runner, CartReport(outcome="collected", elixir=50_000))

    EMPTY = CartReport(outcome="locked_empty", held=0, capacity=1_600_000)

    def _visits(
        self,
        runner: AttackRunner,
        battles: int,
        trips: list[CartReport] | None = None,
        stock: VillageStock | None = None,
    ) -> MagicMock:
        """Open the attack menu for this many rounds, each one a battle, counting trips."""
        with (
            patch.object(attack, "collect_cart", side_effect=trips or [self.EMPTY] * 10) as trip,
            patch.object(attack, "read_builder_stock", return_value=stock),
            patch.object(runner, "_frame", return_value=b"home"),
        ):
            for _ in range(battles):
                runner._visit_cart(b"home")
                # What a matched battle does to the count, as `_run_night` does.
                if runner._since_cart is not None:
                    runner._since_cart += 1
        return trip

    def test_the_first_round_goes_and_then_every_few_battles(self) -> None:
        """A run can open with a cart already holding most of its ceiling.

        Measured on 2026-09-25: a run that started with 1 256 000 of 1 600 000
        in the cart would have paid three battles into it before its first trip.
        """
        runner = self._runner()
        trip = self._visits(runner, 2 * attack.CART_EVERY + 1)
        assert trip.call_count == 3
        assert runner._cart == self.EMPTY

    def test_the_trip_empties_the_cart_whatever_the_stop_share(self) -> None:
        """It is the elixir's only way into the storages, not just the stop's reading."""
        runner = self._runner()
        runner.stop_at = 0
        self._visits(runner, 1).assert_called_once_with(runner.adb, DISPLAY)

    def test_a_look_that_could_not_say_is_taken_again_at_once(self) -> None:
        """A missed tap is no evidence of a full cart, so the visit goes again.

        Within the one visit, because a series is started again around every
        loan and a count kept across rounds would start from nothing each time.
        """
        runner = self._runner()
        room = CartReport(outcome="locked_holding", held=10, capacity=1_600_000)
        trip = self._visits(runner, 1, [CartReport(outcome="not_found"), room])
        assert trip.call_count == 2
        assert runner._cart == room

    def test_a_cart_that_never_reads_leaves_the_stop_to_the_storages(self) -> None:
        """Taken as empty for ever, it would keep full storages farming all night."""
        runner = self._runner()
        missed = CartReport(outcome="not_found")
        trip = self._visits(runner, 1, [missed] * attack.CART_LOOKS)
        assert trip.call_count == attack.CART_LOOKS
        assert self._stood_down(runner, runner._cart)

    def test_a_payout_that_filled_the_storages_is_looked_at_again(self) -> None:
        """The storages took what they had room for, and the rest is still in the cart.

        Measured on 2026-11-17: storages 30 941 short of full, a full cart, and
        five battles played before the next trip read it.
        """
        runner = self._runner()
        paid = CartReport(outcome="collected", elixir=30_941)
        kept = CartReport(outcome="locked_holding", held=1_569_059, capacity=1_600_000)
        trip = self._visits(runner, 1, [paid, kept], self.FULL)
        assert trip.call_count == 2
        assert runner._cart == kept
        assert self._stood_down(runner, runner._cart)

    def test_a_payout_the_storage_had_room_for_is_the_whole_cart(self) -> None:
        """Past `stop_at` and short of the ceiling, the storage still took all of it."""
        runner = self._runner()
        paid = CartReport(outcome="collected", elixir=427_000)
        trip = self._visits(runner, 1, [paid], VillageStock(gold=95, elixir=92, dark=0))
        assert trip.call_count == 1
        assert runner._cart == paid

    def test_a_filled_elixir_storage_is_enough_whatever_the_gold(self) -> None:
        runner = self._runner()
        paid = CartReport(outcome="collected", elixir=30_941)
        kept = CartReport(outcome="locked_holding", held=1_500_000, capacity=1_600_000)
        trip = self._visits(runner, 1, [paid, kept], VillageStock(gold=10, elixir=100, dark=0))
        assert trip.call_count == 2
        assert runner._cart == kept

    def test_a_trip_hands_back_the_village_as_the_payout_left_it(self) -> None:
        """Measured on #341: the frame from before the trip read 610 566 elixir after a 427 000 payout."""
        runner = self._runner()
        paid = CartReport(outcome="collected", elixir=427_000)
        with (
            patch.object(attack, "collect_cart", return_value=paid),
            patch.object(attack, "read_builder_stock", return_value=None),
            patch.object(runner, "_frame", return_value=b"after"),
        ):
            assert runner._visit_cart(b"before") == b"after"
            # The next round has no trip due, so the frame it brought stands.
            assert runner._visit_cart(b"before") == b"before"

    def test_the_home_village_has_no_cart_to_look_in(self) -> None:
        runner = self._runner()
        runner.world = "day"
        self._visits(runner, 1).assert_not_called()
        assert runner._since_cart is None

    def test_a_trip_the_emulator_broke_off_is_taken_again_next_round(self) -> None:
        """Counted as made, it would leave a full village's stop to the storages alone."""
        runner = self._runner()
        runner._since_cart = attack.CART_EVERY
        with (
            patch.object(attack, "collect_cart", side_effect=AdbControlError("status -2")),
            pytest.raises(AdbControlError),
        ):
            runner._visit_cart(b"home")
        assert runner._since_cart == attack.CART_EVERY
        self._visits(runner, 1).assert_called_once()

    def test_a_round_between_trips_decides_on_the_last_reading(self) -> None:
        """Opening the menu keeps the cart the last trip read, rather than forgetting it.

        Forgotten, every round between two trips would find no reading and
        leave the stop to the storages alone, which ends a run whose cart
        still has room.
        """
        runner = self._runner()
        room = CartReport(outcome="locked_holding", held=10, capacity=1_600_000)
        runner._cart = room
        runner._since_cart = 1
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b"home"),
            patch.object(attack, "idle_disconnected", return_value=False),
            patch.object(attack, "loading_screen", return_value=False),
            patch.object(attack, "battle_over", return_value=False),
            patch.object(attack, "current_world", return_value="night"),
            patch.object(runner, "_settle_ceilings"),
            patch.object(attack, "collect_cart") as trip,
            patch.object(runner, "_tap"),
            patch.object(attack, "night_attack_menu", return_value=True),
            patch.object(runner, "_note_stars_reset"),
        ):
            assert runner._open_attack_menu() == b"home"
        trip.assert_not_called()
        assert runner._cart == room
        assert not self._stood_down(runner, runner._cart)

    def test_a_matched_battle_counts_towards_the_next_trip_whatever_went_down(self) -> None:
        """Every attack there is also a defence, and the defence is what pays in."""
        runner = self._runner()
        runner._since_cart = 0
        with (
            patch.object(runner, "_open_attack_menu", return_value=b""),
            patch.object(runner, "_stood_down", return_value=None),
            patch.object(runner, "_find_opponent", return_value=b"battle"),
            patch.object(runner, "_deploy_night", return_value=None),
        ):
            assert runner.run().outcome == "nothing_deployed"
        assert runner._since_cart == 1


class HandedPlanTests(unittest.TestCase):
    """A plan passed in is played on its own village instead of asking the AI."""

    def test_the_builder_base_plays_a_plan_handed_in(self) -> None:
        """It used to fall back to the flat plan whatever it was given."""
        plan = plans.default_night().model_copy(update={"troops_after": 9, "reason": "written"})
        runner = AttackRunner(
            adb=_adb(),
            display=DISPLAY,
            world="night",
            thresholds=LootThresholds(),
            ai=GeminiClient(api_key="not-a-real-key", settings=GeminiSetting()),
            plan=plan,
        )
        with patch.object(GeminiClient, "generate_structured") as asked:
            assert runner._night_plan(b"") is plan
        assert runner.played is plan
        asked.assert_not_called()


class DayRoundTests(unittest.TestCase):
    """One home village round from the attack menu to the report."""

    def _round(
        self, views: list[ScoutView | None], *, took: bool = True, **settings: object
    ) -> tuple[object, list[tuple[int, int]], MagicMock, MagicMock]:
        """Play one round over canned scout readings.

        `settings` covers what the round is judged against: `strength` for the
        army screen, or `strengths` for a round whose two readings of it differ,
        plus `max_skips` and `stop` for the runner, all defaulting to a full
        army that never stops with the 500k gold threshold.
        """
        runner = AttackRunner(
            adb=_adb(),
            display=DISPLAY,
            thresholds=THRESHOLDS,
            max_skips=int(settings.get("max_skips", 20)),
            should_stop=lambda: bool(settings.get("stop", False)),
        )
        taps: list[tuple[int, int]] = []
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_open_attack_menu", return_value=b"home"),
            patch.object(runner, "_stood_down", return_value=None),
            patch.object(runner, "_tap", side_effect=taps.append),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(
                attack,
                "army_strength",
                side_effect=settings.get("strengths", [settings.get("strength", (305, 305))] * 4),
            ),
            patch.object(
                runner,
                "_scout",
                side_effect=[(view, b"scout") if view else None for view in views],
            ),
            patch.object(runner, "_deploy") as deployed,
            patch.object(runner, "_wait_out_battle", return_value=took),
            patch.object(AdbController, "back") as back,
            patch.object(attack, "uncovered", return_value="day") as self.uncovered,
            patch.object(attack, "current_world", return_value="day"),
        ):
            report = runner.run()
        return report, taps, deployed, back

    def test_a_poor_opponent_is_skipped_and_a_rich_one_attacked(self) -> None:
        report, taps, deployed, _ = self._round([POOR, RICH])
        assert report.attacked == RICH.loot
        assert report.skipped == 1
        assert (report.outcome, report.forced) == ("took_loot", False)
        deployed.assert_called_once_with(b"scout")
        assert taps == [attack.FIND_MATCH, attack.ARMY_ATTACK, attack.NEXT_TARGET]

    def test_an_army_under_half_the_camp_backs_out_before_the_fee(self) -> None:
        report, taps, deployed, back = self._round([RICH], strength=(100, 305))
        assert report.attacked is None
        assert report.outcome == "army_short"
        deployed.assert_not_called()
        back.assert_called_once()
        assert taps == [attack.FIND_MATCH]

    def test_one_bad_reading_of_the_army_is_checked_before_the_series_is_given_up(self) -> None:
        """A misread is the same shape as a real short army, and now costs the night.

        `split_numbers` cuts the row wherever a glyph misses its template rather
        than dropping it, so one poor leading digit turns `305/305` into
        `(5, 305)` — two numbers, so the reader's own guard passes it. The
        second reading is what separates the two, and a fault that is real
        reads the same twice.
        """
        report, _, deployed, back = self._round([RICH], strengths=[(5, 305), (305, 305)])
        assert report.outcome == "took_loot"
        deployed.assert_called_once_with(b"scout")
        back.assert_not_called()

    def test_a_second_reading_that_will_not_resolve_plays_the_round(self) -> None:
        """Unreadable is not agreement, and the two mistakes cost different things.

        A battle fought with too few troops costs nothing; a night stood down
        for a frame nobody could read costs every round of it.
        """
        report, _, deployed, _ = self._round([RICH], strengths=[(5, 305), None])
        assert report.outcome == "took_loot"
        deployed.assert_called_once_with(b"scout")

    def test_an_army_short_of_the_camp_but_over_half_still_attacks(self) -> None:
        """A camp bigger than the saved army is a barracks upgrade nobody re-armed.

        Training is instant, so that army is as full as it will ever be, and it
        still fights. Standing the run down for it would cost every round from
        the upgrade until the player notices.
        """
        report, _, deployed, _ = self._round([RICH], strength=(220, 305))
        assert report.outcome == "took_loot"
        deployed.assert_called_once_with(b"scout")

    def test_too_many_skips_ends_the_search_through_the_button(self) -> None:
        report, taps, deployed, _ = self._round([POOR, POOR], max_skips=1)
        assert (report.outcome, report.skipped) == ("all_skipped", 1)
        assert taps[-1] == END_BATTLE
        deployed.assert_not_called()

    def test_a_stop_leaves_a_skippable_opponent_without_attacking(self) -> None:
        report, taps, deployed, _ = self._round([RICH], stop=True)
        assert report.outcome == "stopped"
        assert taps[-1] == END_BATTLE
        deployed.assert_not_called()

    def test_a_forced_battle_is_played_whatever_the_loot_and_the_stop(self) -> None:
        report, _, deployed, _ = self._round([FORCED], stop=True)
        assert report.attacked == POOR.loot
        assert (report.outcome, report.forced) == ("took_loot", True)
        deployed.assert_called_once()

    def test_a_battle_nobody_could_read_is_not_called_a_failure(self) -> None:
        report, _, _, _ = self._round([RICH], took=False)
        assert report.outcome == "loot_unread"

    def test_no_opponent_at_all_is_reported_and_left_through_the_button_only_if_one_is_up(
        self,
    ) -> None:
        report, taps, _, _ = self._round([None])
        assert report.outcome == "no_opponent"
        assert END_BATTLE not in taps

    def test_a_search_given_up_on_is_left_for_the_village(self) -> None:
        """Left on its screen, the next round pressed `back` at it for three minutes (2026-11-28)."""
        report, _, _, _ = self._round([None])
        assert report.outcome == "no_opponent"
        self.uncovered.assert_called_once()

    def test_a_search_is_waited_out_as_long_as_the_builder_bases(self) -> None:
        """Walking away at 30 s left the game to find an opponent and start the battle alone."""
        runner = AttackRunner(adb=_adb(), display=DISPLAY, thresholds=THRESHOLDS)
        with (
            patch.object(attack, "uncovered", return_value="day"),
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_open_attack_menu", return_value=b"home"),
            patch.object(runner, "_stood_down", return_value=None),
            patch.object(runner, "_tap"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "army_strength", return_value=(305, 305)),
            patch.object(runner, "_scout", return_value=None) as scout,
        ):
            assert runner.run().outcome == "no_opponent"
        scout.assert_called_once_with(attack.SEARCH_PATIENCE, leaving=None)


class BattleWaitTests(unittest.TestCase):
    def _runner(self, **fields: object) -> AttackRunner:
        return AttackRunner(adb=_adb(), display=DISPLAY, thresholds=LootThresholds(), **fields)

    def test_the_countdown_ending_hands_back_the_first_battle_frame(self) -> None:
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b"battle"),
            patch.object(attack, "read_scout", side_effect=[RICH, FORCED]),
        ):
            assert runner._wait_for_battle() == b"battle"

    def test_a_panel_that_stops_reading_ends_the_wait_without_a_frame(self) -> None:
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "read_scout", return_value=None),
        ):
            assert runner._wait_for_battle() is None
        with (
            patch.object(attack.time, "sleep"),
            patch.object(attack, "COUNTDOWN_ATTEMPTS", 2),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "read_scout", return_value=RICH),
        ):
            assert runner._wait_for_battle() is None

    def test_the_matchmaker_is_held_until_a_card_row_appears(self) -> None:
        runner = self._runner(world="night")
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_tap") as tapped,
            patch.object(runner, "_frame", return_value=b"battle"),
            patch.object(attack, "searching_opponent", side_effect=[True, False]),
            patch.object(attack, "current_world", return_value=None),
            patch.object(attack, "card_groups", return_value=[[164]]),
        ):
            assert runner._find_opponent() == b"battle"
        tapped.assert_called_once_with(NIGHT_FIND)

    def test_a_stop_cancels_the_search_and_a_search_that_drags_is_restarted(self) -> None:
        runner = self._runner(world="night", should_stop=lambda: True)
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_tap") as tapped,
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "_matched", return_value=False),
        ):
            assert runner._find_opponent() is None
        assert [call.args[0] for call in tapped.call_args_list] == [NIGHT_FIND, SEARCH_CANCEL]
        patient = self._runner(world="night")
        with (
            patch.object(attack.time, "sleep"),
            patch.object(attack, "SEARCH_PATIENCE", 0),
            patch.object(patient, "_tap") as tapped,
            patch.object(patient, "_frame", return_value=b""),
            patch.object(attack, "_matched", return_value=False),
            patch.object(attack, "night_attack_menu", return_value=True),
        ):
            assert patient._find_opponent() is None
        # Every search after the first reopens the dialog the cancel left behind.
        assert [call.args[0] for call in tapped.call_args_list] == [
            NIGHT_FIND,
            SEARCH_CANCEL,
            *[attack.HOME_ATTACK, NIGHT_FIND, SEARCH_CANCEL] * (attack.SEARCH_ATTEMPTS - 1),
        ]

    def test_a_dialog_that_does_not_come_back_after_a_cancel_ends_the_search(self) -> None:
        """取消 lands on the village, so the next 立即尋找 would tap the map."""
        runner = self._runner(world="night")
        with (
            patch.object(attack.time, "sleep"),
            patch.object(attack, "SEARCH_PATIENCE", 0),
            patch.object(runner, "_tap") as tapped,
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "_matched", return_value=False),
            patch.object(attack, "night_attack_menu", return_value=False),
        ):
            assert runner._find_opponent() is None
        assert [call.args[0] for call in tapped.call_args_list] == [
            NIGHT_FIND,
            SEARCH_CANCEL,
            attack.HOME_ATTACK,
        ]
        # A menu this round could not open, not a matchmaker that found nobody.
        assert runner._stuck == "no_attack_menu"
        with (
            patch.object(runner, "_open_attack_menu", return_value=b""),
            patch.object(runner, "_stood_down", return_value=None),
            patch.object(runner, "_find_opponent", return_value=None),
        ):
            assert runner.run().outcome == "no_attack_menu"

    def test_a_match_that_opened_under_the_cancel_is_played(self) -> None:
        """The last second of a search can open a battle, and 取消 then hits its card row."""
        runner = self._runner(world="night")
        with (
            patch.object(attack.time, "sleep"),
            patch.object(attack, "SEARCH_PATIENCE", 0),
            patch.object(runner, "_tap") as tapped,
            patch.object(runner, "_frame", return_value=b"battle"),
            patch.object(attack, "_matched", return_value=True),
        ):
            assert runner._find_opponent() == b"battle"
        assert [call.args[0] for call in tapped.call_args_list] == [NIGHT_FIND, SEARCH_CANCEL]

    def test_a_match_that_opened_under_a_stop_is_played_out(self) -> None:
        """Returned as nothing, it ran its whole timer with every card in hand (#344)."""
        runner = self._runner(world="night", should_stop=lambda: True)
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_tap") as tapped,
            patch.object(runner, "_frame", return_value=b"battle"),
            patch.object(attack, "_matched", return_value=True),
        ):
            assert runner._find_opponent() == b"battle"
        assert [call.args[0] for call in tapped.call_args_list] == [NIGHT_FIND, SEARCH_CANCEL]

    def test_the_village_a_cancel_leaves_behind_is_not_a_match(self) -> None:
        """Its own buttons read as a card row, and it was deployed into as an opponent."""
        runner = self._runner(world="night")
        village = (FRAMES / "hud_night.png").read_bytes()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(attack.time, "monotonic", side_effect=[0.0, 0.0, 1e9]),
            patch.object(attack, "SEARCH_ATTEMPTS", 1),
            patch.object(runner, "_tap"),
            patch.object(runner, "_frame", return_value=village),
        ):
            assert runner._find_opponent() is None

    def test_the_stage_after_a_result_is_a_village_or_another_card_row(self) -> None:
        runner = self._runner(world="night")
        with (
            patch.object(runner, "_leave_result"),
            patch.object(runner, "_frame", return_value=b"next"),
            patch.object(attack, "current_world", side_effect=["night", None, None]),
            patch.object(attack, "card_groups", side_effect=[[[164]], []]),
        ):
            assert runner._next_stage() is None
            assert runner._next_stage() == b"next"
            assert runner._next_stage() is None


class DeploymentTests(unittest.TestCase):
    def _runner(self) -> AttackRunner:
        return AttackRunner(adb=_adb(), display=DISPLAY, thresholds=LootThresholds())

    def _row(self, **kw: object) -> BattleRow:
        fields: dict[str, object] = {
            "troops": [100, 200],
            "machine": [400],
            "heroes": [500, 600],
            "rages": [900],
            "freezes": [1000],
            "rage_count": 2,
            "freeze_count": 3,
            "frame": b"",
        }
        fields.update(kw)
        return BattleRow(**fields)  # type: ignore[arg-type]

    def test_the_row_is_classified_off_the_opening_frame_and_the_plan_names_the_machine(
        self,
    ) -> None:
        runner = self._runner()
        siege = AttackPlan(steps=[_step("siege", (25, 27)), _step("troops", (37.5, 12), (14, 42))])
        rows: list[BattleRow] = []
        with (
            patch.object(runner, "_settle_zoom", side_effect=lambda frame: frame),
            patch.object(runner, "_settle_camera", side_effect=lambda frame: frame),
            patch.object(attack, "card_groups", return_value=[[171, 293], [557, 683], [1181]]),
            patch.object(attack, "counted_cards", return_value=[1181]),
            patch.object(attack, "freeze_cards", return_value=[]),
            patch.object(attack, "card_count", return_value=4),
            patch.object(runner, "_plan", return_value=siege),
            patch.object(runner, "_frame", return_value=b"battle"),
            patch.object(
                runner,
                "_flank",
                side_effect=lambda _battle, plan: (DEPLOY_LINES["top_left"], plan),
            ),
            patch.object(
                runner, "_play_tactic", side_effect=lambda plan, anchors, row: rows.append(row)
            ),
        ):
            runner._deploy(b"opening")
        [row] = rows
        assert (row.troops, row.machine, row.heroes) == ([171, 293], [557], [683])
        assert (row.rages, row.freezes, row.rage_count) == ([1181], [], 4)

    def test_a_plan_with_no_siege_step_reads_every_one_off_card_as_a_hero(self) -> None:
        runner = self._runner()
        rows: list[BattleRow] = []
        with (
            patch.object(runner, "_settle_zoom", side_effect=lambda frame: frame),
            patch.object(runner, "_settle_camera", side_effect=lambda frame: frame),
            patch.object(attack, "card_groups", return_value=[[171], [557, 683]]),
            patch.object(attack, "counted_cards", return_value=[]),
            patch.object(attack, "freeze_cards", return_value=[]),
            patch.object(
                runner,
                "_plan",
                return_value=plans.default_day().model_copy(
                    update={"steps": [_step("troops", (37.5, 12), (14, 42))]}
                ),
            ),
            patch.object(runner, "_frame", return_value=b"battle"),
            patch.object(
                runner,
                "_flank",
                side_effect=lambda _battle, plan: (DEPLOY_LINES["top_left"], plan),
            ),
            patch.object(
                runner, "_play_tactic", side_effect=lambda plan, anchors, row: rows.append(row)
            ),
        ):
            runner._deploy(b"opening")
        assert (rows[0].machine, rows[0].heroes) == ([], [557, 683])

    def test_the_tactic_goes_in_without_waiting_out_the_scout_countdown(self) -> None:
        """Measured 2026-09-26: a drop with 8 秒 left started the battle, and the
        boundary read the same off the countdown frame as off the battle frame.
        """
        runner = self._runner()
        with (
            patch.object(runner, "_settle_zoom", side_effect=lambda frame: frame),
            patch.object(runner, "_settle_camera", side_effect=lambda frame: frame),
            patch.object(attack, "card_groups", return_value=[[171], [557]]),
            patch.object(attack, "counted_cards", return_value=[]),
            patch.object(attack, "freeze_cards", return_value=[]),
            patch.object(runner, "_plan", return_value=plans.default_day()),
            patch.object(runner, "_frame", return_value=b"countdown"),
            patch.object(runner, "_wait_for_battle") as waited,
            patch.object(
                runner,
                "_flank",
                side_effect=lambda _battle, plan: (DEPLOY_LINES["top_left"], plan),
            ) as flanked,
            patch.object(runner, "_play_tactic"),
        ):
            runner._deploy(b"opening")
        waited.assert_not_called()
        assert flanked.call_args.args[0] == b"countdown"

    def test_no_cards_on_the_row_means_nothing_to_deploy(self) -> None:
        runner = self._runner()
        with (
            patch.object(runner, "_settle_zoom", side_effect=lambda frame: frame),
            patch.object(runner, "_settle_camera", side_effect=lambda frame: frame),
            patch.object(attack, "card_groups", return_value=[]),
            patch.object(runner, "_play_tactic") as played,
        ):
            runner._deploy(b"")
        played.assert_not_called()

    def test_a_battle_with_no_lattice_plays_the_preset_flank_unbent(self) -> None:
        runner = self._runner()
        with (
            patch.object(runner, "_clear_flank", side_effect=lambda frame, preset: frame),
            patch.object(runner, "_keep_opening"),
            patch.object(attack, "read_field", return_value="no_model"),
        ):
            flank, played = runner._flank(b"battle", plans.default_day())
        assert flank == deploy_candidates(plans.default_day())[0]
        assert played == plans.default_day()

    def _two_passes(
        self, runner: AttackRunner, anchors: tuple[tuple[int, int], ...]
    ) -> tuple[list[tuple[int, int]], list[list[tuple[int, int]]]]:
        """One troop card over a pass that drains nothing and one that empties it.

        Hands back the line `_spread_troops` ended on and where each pass dropped.
        """
        drops: list[list[tuple[int, int]]] = []

        def tapped(
            _self: object, points: list[tuple[int, int]], display: object, **_: object
        ) -> None:
            drops.append(points[1:])

        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "card_count", return_value=3),
            patch.object(attack, "card_drained", side_effect=[[], [100]]),
            patch.object(attack, "live_cards", side_effect=[[100], []]),
            patch.object(AdbController, "tap_many", autospec=True, side_effect=tapped),
        ):
            used = runner._spread_troops([100], anchors, 0)
        return used, drops

    def test_a_preset_flank_that_takes_nothing_is_still_pushed_out(self) -> None:
        """A village grown over the preset is what the push was always for."""
        runner = self._runner()
        used, _ = self._two_passes(runner, DEPLOY_LINES["top_left"])
        assert used == deploy_line(LINE_POINTS, *attack.push_line(DEPLOY_LINES["top_left"], 1))

    def test_each_act_reaches_its_own_tap(self) -> None:
        runner = self._runner()
        line = deploy_line(LINE_POINTS, *DEPLOY_LINES["top_left"])
        row = self._row()
        with (
            patch.object(runner, "_drop_at") as dropped,
            patch.object(runner, "_pour") as poured,
            patch.object(runner, "_cast") as cast,
        ):
            runner._act(_step("siege", (25, 27)), row, line)
            runner._act(_step("troops", (37.5, 12), (14, 42)), row, line)
            runner._act(_step("rage", (30, 30), (45, 30), (30, 43)), row, line)
            runner._act(_step("freeze", (50, 46), (60, 46)), row, line)
        dropped.assert_called_once_with([400], (400, 243))
        poured.assert_called_once_with([100, 200], line, b"", 1)
        # Two bottles' worth of rage against three points asked for, and a
        # freeze card holding three against the two it was given.
        assert len(cast.call_args_list[0].args[1]) == 2
        assert len(cast.call_args_list[1].args[1]) == 2

    def test_a_hero_aimed_inside_the_troops_line_goes_down_on_it(self) -> None:
        """The planner copies the prompt's base line; the troops go down on the boundary.

        A spot nearer the village than that line is refused ground, and the retry
        sends every refused card to one shared spot seconds later.
        """
        line = deploy_line(LINE_POINTS, *DEPLOY_LINES["top_left"])
        mid = line[len(line) // 2]
        inside, outside = (mid[0] + 50, mid[1] + 30), (mid[0] - 50, mid[1] - 30)
        moved = onto_line(inside, line, SCREEN_CENTRE)
        assert moved != inside
        assert min(attack._gap(moved, a, b) for a, b in itertools.pairwise(line)) < 1
        assert onto_line(outside, line, SCREEN_CENTRE) == outside
        # Square across the line's middle, towards the village: close enough to
        # be on it already, far enough to be meant for somewhere else.
        (ax, ay), (bx, by) = DEPLOY_LINES["top_left"]
        span = math.dist((ax, ay), (bx, by))
        towards = ((by - ay) / span, (ax - bx) / span)
        for depth in (5, 200):
            aimed = (round(mid[0] + towards[0] * depth), round(mid[1] + towards[1] * depth))
            assert onto_line(aimed, line, SCREEN_CENTRE) == aimed
        # Facing a bend between two legs, which projects just off the end of both.
        assert onto_line((340, 390), line, SCREEN_CENTRE) != (340, 390)
        # Past the end of the line is where the heroes clearing the outside go,
        # and by distance from the middle this one reads as 46 px inside.
        assert onto_line((700, 110), line, SCREEN_CENTRE) == (700, 110)
        # Another flank altogether is the planner meaning somewhere else.
        assert onto_line((1100, 300), line, SCREEN_CENTRE) == (1100, 300)

        runner = self._runner()
        row = self._row()
        with patch.object(runner, "_drop_at") as dropped:
            runner._act(_step("hero", (inside[0] / 16, inside[1] / 9)), row, line)
        assert dropped.call_args.args[1] == onto_line(inside, line, SCREEN_CENTRE)

    def test_a_freeze_card_spends_its_bottles_on_separate_points(self) -> None:
        """One card holds three, and slicing to the card count stacked all three.

        `wanted` counted the freeze *cards* where rage counted its bottles, so a
        single card kept `targets[:1]` and `_cast`, which taps once per bottle,
        put the whole cargo on that one spot — one spell's worth of effect for
        three bottles. Measured over a day of recorded farming, `held 3, tapped
        4` on 65 rounds against a tactic line reading `freeze x3` on each.
        """
        runner = self._runner()
        line = deploy_line(LINE_POINTS, *DEPLOY_LINES["top_left"])
        row = self._row(freezes=[1000], freeze_count=3)
        with patch.object(runner, "_cast") as cast:
            runner._act(_step("freeze", (25, 25), (50, 30), (70, 55)), row, line)
        targets = cast.call_args.args[1]
        assert len(set(targets)) == 3

    def test_a_one_off_drop_is_one_shell_round_trip_and_is_written_down(self) -> None:
        runner = self._runner()
        with patch.object(AdbController, "tap_many") as tapped:
            runner._drop_at([400, 500], (600, 300))
            runner._drop_at([], (600, 300))
        tapped.assert_called_once()
        assert tapped.call_args.args[0] == [
            (400, CARD_ROW_Y),
            (600, 300),
            (500, CARD_ROW_Y),
            (600, 300),
        ]
        assert runner._sending == {400: (600, 300), 500: (600, 300)}

    def test_pouring_taps_a_counted_card_as_many_times_as_it_holds_and_the_rest_a_whole_pass(
        self,
    ) -> None:
        runner = self._runner()
        line = deploy_line(LINE_POINTS)
        with (
            patch.object(attack, "card_count", side_effect=[3, None]),
            patch.object(runner, "_tap"),
            patch.object(AdbController, "tap_many") as tapped,
        ):
            runner._pour([100, 200], line, b"")
        assert [len(call.args[0]) for call in tapped.call_args_list] == [4, DROPS_PER_PASS]

    def test_a_card_of_44_empties_in_one_pour_and_a_count_read_high_is_capped(self) -> None:
        """The user's 44 valkyries went down in two batches at 24 a pass; a misread x12 has read 121."""
        runner = self._runner()
        line = deploy_line(LINE_POINTS)
        with (
            patch.object(attack, "card_count", side_effect=[44, 121]),
            patch.object(runner, "_tap"),
            patch.object(AdbController, "tap_many") as tapped,
        ):
            runner._pour([100, 200], line, b"")
        assert [len(call.args[0]) for call in tapped.call_args_list] == [45, attack.CARD_TAPS]
        assert 45 <= attack.CARD_TAPS < 121

    def test_troops_split_over_two_steps_pour_half_then_the_rest(self) -> None:
        """An even share first, rounded up; the last step empties with its one tap of slack.

        A card whose count will not read cannot be shared, so it all goes on the last step.
        """
        runner = self._runner()
        line = deploy_line(LINE_POINTS)
        with (
            patch.object(
                attack, "card_count", side_effect=lambda _frame, card: {100: 5}.get(card)
            ),
            patch.object(runner, "_tap"),
            patch.object(AdbController, "tap_many") as tapped,
        ):
            runner._pour([100, 200], line, b"", 2)
            first = [len(call.args[0]) for call in tapped.call_args_list]
            tapped.reset_mock()
            runner._pour([100, 200], line, b"", 1)
        assert first == [3]
        assert [len(call.args[0]) for call in tapped.call_args_list] == [3, DROPS_PER_PASS]

    def test_the_one_reading_sends_what_never_landed_again_and_spreads_what_is_still_held(
        self,
    ) -> None:
        runner = self._runner()
        line = deploy_line(LINE_POINTS)
        moved = deploy_line(LINE_POINTS, *attack.push_line(DEPLOY_LINES["top_left"], 1))
        runner._sending = {500: (1, 1), 600: (2, 2)}
        with (
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "field_units", return_value=[500]),
            patch.object(attack, "live_cards", return_value=[100]),
            patch.object(runner, "_spread_troops", return_value=moved) as spread,
            patch.object(runner, "_drop_singles", return_value=([600], [600])) as singles,
        ):
            runner._settle_drops([100, 200], line, DEPLOY_LINES["top_left"])
        assert runner._sending == {}
        assert runner._onfield == [500, 600]
        spread.assert_called_once_with([100], DEPLOY_LINES["top_left"], 0)
        assert singles.call_args.args[0] == [600]
        # The retry and the leftovers go where the troops ended up landing.
        assert singles.call_args.args[1] == moved
        assert runner._line == moved
        # Where it was refused goes along, so the retry does not aim there again.
        assert singles.call_args.kwargs["refused"] == [(2, 2)]

    def test_the_one_reading_gives_the_last_drop_its_health_bar_first(self) -> None:
        """Read the instant a pause opens, a hero that landed has no bar yet.

        The retry then taps its card again, which is its ability.
        """
        runner = self._runner()
        with (
            patch.object(AdbController, "tap_many"),
            patch.object(attack.time, "monotonic", return_value=100.0),
        ):
            runner._drop_at([500], (600, 300))
        order: list[str] = []
        with (
            patch.object(attack.time, "monotonic", return_value=100.4),
            patch.object(
                attack.time, "sleep", side_effect=lambda s: order.append(f"sleep {s:.1f}")
            ),
            patch.object(runner, "_frame", side_effect=lambda label: order.append(label) or b""),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "field_units", return_value=[500]),
            patch.object(attack, "live_cards", return_value=[]),
        ):
            runner._settle_drops([100], deploy_line(LINE_POINTS), DEPLOY_LINES["top_left"])
        assert order == [f"sleep {HERO_SETTLE - 0.4:.1f}", "settled"]

    def test_an_outcome_tells_a_battle_nobody_read_from_one_that_never_landed(self) -> None:
        runner = self._runner()
        assert runner._outcome(True) == "took_loot"
        assert runner._outcome(False) == "loot_unread"
        runner._seen = POOR.loot
        assert runner._outcome(False) == "nothing_deployed"
        runner._deployed = True
        assert runner._outcome(False) == "no_loot"


class GameLeftTests(unittest.TestCase):
    """A round the game left: nothing more is tapped, and the round says so.

    On 2026-11-27 the game left LDPlayer two seconds into a home battle. The
    settled frame was the launcher, read as four heroes refused; their retries
    tapped its promotion icons, and the abilities and spells after them landed
    on a Play Store install sheet and a paid app's page.
    """

    LAUNCHER = (FRAMES / "ldplayer_launcher.png").read_bytes()
    POPUP = (FRAMES / "battle_dimmed_by_popup.png").read_bytes()

    def _runner(self, world: str = "day") -> AttackRunner:
        return AttackRunner(adb=_adb(), display=DISPLAY, world=world, thresholds=LootThresholds())

    def _gone(self) -> object:
        return patch.object(AdbController, "in_front", return_value=False)

    def test_the_launcher_after_the_burst_is_judged_by_no_reader_and_tapped_by_nothing(
        self,
    ) -> None:
        runner = self._runner()
        runner._sending = {557: (176, 499), 683: (334, 384), 804: (334, 384), 927: (334, 384)}
        with (
            self._gone(),
            patch.object(runner, "_frame", return_value=self.LAUNCHER),
            patch.object(attack, "field_units") as bars,
            patch.object(attack, "live_cards") as cards,
            patch.object(AdbController, "tap_many") as bursts,
            patch.object(AdbController, "tap") as taps,
            patch.object(attack.time, "sleep"),
            pytest.raises(attack.GameLeftError),
        ):
            runner._settle_drops(
                [172, 293, 413], deploy_line(LINE_POINTS), DEPLOY_LINES["top_left"]
            )
        bars.assert_not_called()
        cards.assert_not_called()
        bursts.assert_not_called()
        taps.assert_not_called()

    def test_every_kind_of_battle_input_asks_before_it_goes(self) -> None:
        """A card's select, a burst, a camera drag and the pinch, each refused on its own."""
        runner = self._runner()
        line = deploy_line(LINE_POINTS)
        with (
            self._gone(),
            patch.object(attack, "card_count", return_value=3),
            patch.object(attack, "village_box", return_value=(0, 0, 400, 300)),
            patch.object(AdbController, "tap") as taps,
            patch.object(AdbController, "tap_many") as bursts,
            patch.object(AdbController, "swipe") as swipes,
            patch.object(AdbController, "zoom") as pinches,
        ):
            for move in (
                lambda: runner._pour([100], line, b""),
                lambda: runner._offer_for(3, [164]),
                lambda: runner._pan(b"", (0, 50)),
                lambda: runner._settle_camera(b""),
                lambda: runner._settle_zoom(b""),
            ):
                with pytest.raises(attack.GameLeftError):
                    move()
        taps.assert_not_called()
        bursts.assert_not_called()
        swipes.assert_not_called()
        pinches.assert_not_called()

    def test_a_builder_base_search_the_game_left_ends_on_that_frame(self) -> None:
        """The launcher read as a search still running, and 取消's spot opened an advert on it."""
        runner = self._runner("night")
        for front, sent in (
            ([False], []),
            ([True, False], [attack.NIGHT_FIND]),
            ([True, True, False], [attack.NIGHT_FIND]),
            ([True, True, True, False], [attack.NIGHT_FIND, attack.SEARCH_CANCEL]),
            ([True] * 4 + [False], [attack.NIGHT_FIND, attack.SEARCH_CANCEL]),
            ([True] * 5 + [False], [attack.NIGHT_FIND, attack.SEARCH_CANCEL, attack.HOME_ATTACK]),
        ):
            with (
                patch.object(AdbController, "in_front", side_effect=front),
                patch.object(attack.time, "sleep"),
                # One look a search.
                patch.object(attack.time, "monotonic", side_effect=[0.0, 0.0, 1e9]),
                patch.object(runner, "_frame", return_value=self.LAUNCHER),
                patch.object(runner, "_tap") as taps,
                pytest.raises(attack.GameLeftError),
            ):
                runner._find_opponent()
            assert [call.args[0] for call in taps.call_args_list] == sent, front

    def test_a_home_search_the_game_left_ends_on_that_frame(self) -> None:
        runner = self._runner()
        with (
            self._gone(),
            patch.object(runner, "_frame", return_value=self.LAUNCHER) as looked,
            patch.object(attack.time, "sleep"),
            patch.object(attack.time, "monotonic", side_effect=[0.0, 0.0, 0.0, 1e9]),
            pytest.raises(attack.GameLeftError),
        ):
            runner._scout(attack.SEARCH_PATIENCE)
        looked.assert_called_once()
        # The skips before it are on the report, since each was a fee.
        with (
            patch.object(runner, "_open_attack_menu", return_value=b"home"),
            patch.object(runner, "_stood_down", return_value=None),
            patch.object(runner, "_army_short", return_value=False),
            patch.object(runner, "_scout", side_effect=[(RICH, b""), attack.GameLeftError]),
            patch.object(runner, "thresholds", LootThresholds(min_gold=RICH.loot.gold + 1)),
            patch.object(runner, "_tap"),
            patch.object(attack.time, "sleep"),
        ):
            report = runner.run()
        assert (report.outcome, report.skipped) == ("game_left", 1)
        # The army screen is let through unread, and the tap after it is blind.
        with (
            self._gone(),
            patch.object(runner, "_open_attack_menu", return_value=b"home"),
            patch.object(runner, "_stood_down", return_value=None),
            patch.object(runner, "_frame", return_value=self.LAUNCHER),
            patch.object(runner, "_tap") as taps,
            patch.object(attack.time, "sleep"),
            pytest.raises(attack.GameLeftError),
        ):
            runner.run()
        taps.assert_called_once_with(attack.FIND_MATCH)

    def test_a_menu_with_the_game_gone_ends_the_round_untouched(self) -> None:
        """The launcher reads as a dropped session, whose re-login would tap it."""
        assert attack.idle_disconnected(self.LAUNCHER)
        for world in ("day", "night"):
            runner = self._runner(world)
            with (
                self._gone(),
                patch.object(runner, "_frame", return_value=self.LAUNCHER),
                patch.object(attack, "relogin") as again,
                patch.object(attack.time, "sleep"),
                pytest.raises(attack.GameLeftError),
            ):
                runner.run()
            again.assert_not_called()
        # Gone behind a cart trip, whose frame nobody reads.
        with (
            patch.object(AdbController, "in_front", side_effect=[True, False]),
            patch.object(runner, "_frame", return_value=(FRAMES / "hud_night.png").read_bytes()),
            patch.object(runner, "_settle_ceilings"),
            patch.object(runner, "_visit_cart", return_value=self.LAUNCHER),
            patch.object(runner, "_tap") as taps,
            pytest.raises(attack.GameLeftError),
        ):
            runner.run()
        taps.assert_not_called()

    def test_a_launcher_after_the_loops_own_login_does_not_end_the_series(self) -> None:
        """That login can restart the game, which shows the launcher while it starts."""
        runner = self._runner()
        with (
            patch.object(AdbController, "in_front", side_effect=[True, False, False]),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "idle_disconnected", side_effect=[True, False, False]),
            patch.object(attack, "refuse_taken"),
            patch.object(attack, "relogin", return_value=DISPLAY),
            patch.object(attack, "loading_screen", return_value=False),
            patch.object(attack, "battle_over", return_value=False),
            patch.object(attack, "current_world", return_value=None),
            patch.object(attack, "uncovered") as cleared,
            patch.object(attack, "HOME_ATTEMPTS", 3),
        ):
            assert runner._open_attack_menu() is None
        assert cleared.call_count == 2

    def test_a_builder_base_battle_the_game_left_ends_the_round_on_its_first_look(self) -> None:
        runner = self._runner("night")
        with (
            self._gone(),
            patch.object(runner, "_open_attack_menu", return_value=b"home"),
            patch.object(runner, "_stood_down", return_value=None),
            patch.object(runner, "_find_opponent", return_value=b"battle"),
            patch.object(runner, "_deploy_night", return_value=([164], [307])),
            patch.object(runner, "_frame", return_value=self.LAUNCHER),
            patch.object(attack, "card_drained") as drained,
            patch.object(AdbController, "tap_many") as bursts,
            patch.object(attack.time, "sleep"),
        ):
            report = runner.run()
        assert (report.outcome, report.phases) == ("game_left", 1)
        drained.assert_not_called()
        bursts.assert_not_called()
        # Left while the army was still going down: no stage was played.
        with (
            patch.object(runner, "_open_attack_menu", return_value=b"home"),
            patch.object(runner, "_stood_down", return_value=None),
            patch.object(runner, "_find_opponent", return_value=b"battle"),
            patch.object(runner, "_deploy_night", side_effect=attack.GameLeftError),
        ):
            report = runner.run()
        assert (report.outcome, report.phases) == ("game_left", 0)

    def test_a_home_frame_with_no_battle_on_it_plays_no_further_step(self) -> None:
        """A popup or a result screen: the game is there, and the tactic's taps would land on it."""
        runner = self._runner()
        row = BattleRow(
            troops=[100],
            machine=[],
            heroes=[500],
            rages=[900],
            freezes=[],
            rage_count=4,
            freeze_count=0,
            frame=b"",
        )
        # One reading after a drop, and one in a pause with nothing sent.
        for steps in (
            [_step("hero", (25, 25)), _step("wait", seconds=3), _step("rage", (40, 40))],
            [
                _step("troops", (37.5, 12), (14, 42)),
                _step("wait", seconds=4),
                _step("rage", (40, 40)),
            ],
        ):
            with (
                patch.object(runner, "_frame", return_value=self.POPUP),
                patch.object(attack, "card_count", return_value=4),
                patch.object(AdbController, "tap"),
                patch.object(AdbController, "tap_many") as bursts,
                patch.object(attack.time, "sleep"),
                pytest.raises(attack.BattleGoneError),
            ):
                runner._play_tactic(AttackPlan(steps=steps), DEPLOY_LINES["top_left"], row)
            # The first step's burst and nothing of the rage after the pause.
            assert bursts.call_count == 1, steps[0].act

    def test_a_battle_that_goes_while_its_leftovers_are_emptied_is_still_waited_out(self) -> None:
        runner = self._runner()
        runner._line, runner._last = [(300, 300)], b"battle"
        with (
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "card_groups", return_value=[[100]]),
            patch.object(attack, "counted_cards", return_value=[100]),
            patch.object(runner, "_cast", side_effect=attack.BattleGoneError) as cast,
        ):
            runner._dump_leftovers()
        cast.assert_called_once()

    def test_a_tactic_cut_short_by_no_battle_hands_the_round_to_the_battle_wait(self) -> None:
        runner = self._runner()
        with (
            patch.object(runner, "_settle_zoom", side_effect=lambda frame: frame),
            patch.object(runner, "_settle_camera", side_effect=lambda frame: frame),
            patch.object(attack, "card_groups", return_value=[[171], [557]]),
            patch.object(attack, "counted_cards", return_value=[]),
            patch.object(attack, "freeze_cards", return_value=[]),
            patch.object(runner, "_plan", return_value=plans.default_day()),
            patch.object(runner, "_frame", return_value=b"battle"),
            patch.object(
                runner,
                "_flank",
                side_effect=lambda _battle, plan: (DEPLOY_LINES["top_left"], plan),
            ),
            patch.object(runner, "_play_tactic", side_effect=attack.BattleGoneError),
            patch.object(runner, "_wait_out_battle", return_value=False) as waited,
            patch.object(runner, "_outcome", return_value="loot_unread"),
        ):
            assert runner._fought(b"opening", None) == "loot_unread"
        waited.assert_called_once()


if __name__ == "__main__":
    unittest.main()


class PlateRunnerTests(unittest.TestCase):
    """The builder and laboratory counters, on whichever village is up and without sailing."""

    def test_the_counts_come_off_one_frame_with_nothing_tapped(self) -> None:
        """What `status` asks for: the counters' own digits, and no panel opened for them."""
        runner = plates.PlateRunner(adb=_adb(), display=DISPLAY)
        with (
            patch.object(runner, "_frame", return_value=b"") as captured,
            patch.object(runner, "_tap") as tapped,
            patch.object(plates, "current_world", return_value="night"),
            patch.object(plates, "plate_count", side_effect=[(1, 3), None]) as counted,
        ):
            builder, lab = runner.counts()
        assert (builder.outcome, builder.free, builder.total) == ("counted", 1, 3)
        assert (lab.world, lab.outcome) == ("night", "unread")
        assert [call.args[1] for call in counted.call_args_list] == ["builder", "lab"]
        captured.assert_called_once()
        tapped.assert_not_called()
        with (
            patch.object(runner, "_frame", return_value=b""),
            patch.object(plates, "current_world", return_value=None),
        ):
            assert [count.outcome for count in runner.counts()] == ["not_a_village"] * 2
