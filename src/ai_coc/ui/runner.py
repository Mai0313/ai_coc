"""What every loop needs before it can do anything: a frame, a tap, and the village.

Each of these loops opens the same way — make sure the home village is actually
on screen — and each of them can arrive to find it is not. The game may still be
loading, a panel may be covering it, a dialog may be standing over it, or the
session may have been dropped for idling, which is what a loop that spends
minutes between rounds or inside a battle walks into sooner or later.
"""

from __future__ import annotations

import time
from typing import Literal
import logging
from collections.abc import Callable

from pydantic import BaseModel, PrivateAttr

from ai_coc.models import World, VillageStock, DisplayTarget, StorageCapacity
from ai_coc.constants import COC_PACKAGE
from ai_coc.adapters.adb import ZOOM_PINCHES, AdbController, AdbControlError
from ai_coc.parsers.home import PANEL_CLOSE, STORAGE_BARS, reward_chest, build_panel_open
from ai_coc.parsers.scout import (
    SEARCH_HOME,
    TOPUP_CLOSE,
    topup_ad,
    in_battle,
    read_gems,
    read_stock,
    star_claim,
    home_search,
    open_tooltip,
    session_taken,
    loading_screen,
    storage_capacity,
    idle_disconnected,
    read_builder_stock,
)
from ai_coc.parsers.world import current_world
from ai_coc.parsers.building import game_dialog

from .world import game_left, open_chest, park_camera, claim_star_bonus

logger = logging.getLogger(__name__)

# How long a menu takes to open. Measured against this emulator by walking the
# menus by hand: a capture taken 0.8 s after the tap already had the new menu on
# it, and this leaves room for the emulator being busy.
MENU_SETTLE = 1.0
# How long the game takes to charge for something and repaint what it charged
# for, measured the same way. Walls, buildings and heroes each measured it for
# themselves and all three came out the same.
BUY_SETTLE = 1.5

# The game's own furniture over the map, where a tap opens a window rather than
# a building. Since the 2026-10 overhaul that is the avatar block and league
# badge in the top left, the storage bars down to the shield's in the top right
# (whose bar and + open the shop's shield page), 商店 under them, and the chat
# and clan war buttons down the left. Each box reaches a few pixels past what it
# guards.
HUD_BOXES = ((0, 0, 250, 300), STORAGE_BARS, (1450, 385, 1580, 515), (20, 385, 155, 645))


def on_hud(point: tuple[int, int]) -> bool:
    """Whether a tap here lands on the game's own buttons rather than the map."""
    x, y = point
    return any(left <= x <= right and top <= y <= bottom for left, top, right, bottom in HUD_BOXES)


# Getting back to the village, which four different things can be in the way of,
# and they do not want the same treatment.
#
# A game still loading wants waiting on and nothing else — measured, about twenty
# seconds from a cold launch — so nothing is pressed until the patience runs out.
# A panel a tap opened wants `back`. A dialog wants 取消. And a dropped session
# wants 重新登入遊戲, after which the game reloads from scratch.
#
# **The patience is only owed to a game that might still be starting**, which is
# what `_seen_village` settles: once a village has read, an unreadable frame is a
# panel and waiting on it buys nothing. Each panel used to cost the full patience
# before the first `back`: measured over three live runs of the old wall loop,
# whose village sweep opened one on most of its taps, the stalls were 26, 26 and
# 34 seconds, which is 50 to 80 of a 150 second run spent waiting for a launch
# that had already happened.
HOME_TRIES = 20
LOADING_PATIENCE = 10
LOAD_WAIT = 2.0
BACK_SETTLE = 1.2
# Closing the game and opening it again, which is what the idle-disconnect
# dialog falls back on when its own button did not clear it. How long to leave
# between the two, and how much of the reload to sit through before looking at
# the screen again.
RESTART_SETTLE = 2.0
RELOAD_WAIT = 15.0
# That button: 重新登入遊戲 on the idle dialog and 再試一次 on the lost-connection
# one, written from the same left edge on the same row. Their text spans x
# 421-544 and 421-502 at y 515-545 on `idle_dialog.png` and `connection_lost.png`.
# Measured live on 2026-10-09 by tapping it on LDPlayer (on the takeover sheet,
# whose 重新登入 is the same button): the sheet was gone 3.3 s later and the
# village up at 5.3 s, with the game never restarted. The wait leaves room over
# the 3.3 before the sheet still standing is taken for a tap that did nothing.
RELOGIN_BUTTON = (460, 528)
RELOGIN_WAIT = 8.0


# Where to tap to drop a storage bar's 最大儲存量 tooltip open, one per bar down
# the corner. The x sits inside the bar and well right of the green + buttons,
# which span 1325 to 1368 and buy gems or a shield — the one thing on any of
# these rows that a stray tap must not reach. The y is each bar's own middle,
# the same rows `read_stock` reads its digits from.
#
# The tooltip takes a moment to animate in, and a tap can close one already
# open instead of opening its own, so a capture taken too early or after such
# a tap costs the whole row: `CAPACITY_TRIES` is what pays for that.
STOCK_BAR_X = 1400
STOCK_BAR_Y = (46, 108, 170)
# The home village's tooltip is no toggle since game version 19.32.4: a tap on
# its own bar leaves it open, and a tap on the panel puts it away without
# opening anything, the bars it covers included (measured 2026-11-16: with
# gold's open, a tap on the elixir or the dark bar only closed it, while a tap
# on a bar above an open tooltip opened that bar's at once). So it is shut by a
# tap this far under its bar, inside the panel's first line. The builder base's
# is still the toggle.
TOOLTIP_DROP = 62
TOOLTIP_SETTLE = 1.0
CAPACITY_TRIES = 2


def spell_out(seconds: int) -> str:
    """A countdown as the game writes it, for a message a person reads."""
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} 天 {hours} 小時"
    if hours:
        return f"{hours} 小時 {minutes} 分鐘"
    return f"{minutes} 分鐘"


class SessionTakenError(RuntimeError):
    """Another device logged in to the account, and the command stood down rather than log it out."""


def refuse_taken(png: bytes) -> None:
    """Stand down on a session another device took, ahead of the restart a dropped one gets.

    The sheet is the dropped session's, and that restart is what would log the
    player out of their phone. Raised rather than returned, because it ends the
    whole command from wherever it is read, a battle included.
    """
    if session_taken(png):
        logger.warning("Another device has logged in to this account; leaving the session to it")
        raise SessionTakenError


def relogin(adb: AdbController, display: DisplayTarget) -> DisplayTarget:
    """Log a dropped session in again through its own button, restarting only when that did not.

    A restart needs no coordinates, which is why it used to be the whole answer,
    but a restarted game can come back under LDPlayer's 儲值 promotion, and the
    user asked on 2026-10-09 for the button instead. The game keeps running
    through a tap, so the display only moves when the restart was needed.
    """
    adb.tap(*RELOGIN_BUTTON, display)
    time.sleep(RELOGIN_WAIT)
    if not idle_disconnected(png := adb.screenshot(display, "relogin")):
        return display
    # The player can log in elsewhere during the wait, the tap's own login
    # having just logged them out, and the restart would take it back.
    refuse_taken(png)
    logger.info("The dialog's button did not clear it; restarting the game")
    return restart_game(adb, display)


def restart_game(adb: AdbController, display: DisplayTarget) -> DisplayTarget:
    """Close the game and open it again, and say which display it came back on.

    The display is resolved again because MuMu opens the game on a display of its
    own choosing and nothing promises it picks the same one. One that is not up
    yet is not an error: the old display comes back and the caller, which is
    already looping, asks again on its next pass.
    """
    adb.stop_app(COC_PACKAGE)
    time.sleep(RESTART_SETTLE)
    adb.launch_app(COC_PACKAGE)
    time.sleep(RELOAD_WAIT)
    try:
        return adb.display_for(COC_PACKAGE)
    except AdbControlError:
        logger.info("The game is not on a display yet; looking again shortly")
        return display


class ScreenRunner(BaseModel):
    """One emulator screen, and the two things every loop here does to it.

    **`AttackRunner` is the other subclass, and it is why this is a class at
    all.** It is not a `GameRunner` — it has no use for `_home`, since its way
    back to a village has to cope with a result screen, a matchmaker and a
    server that takes minutes to answer — but it declared these fields with the
    same names, types and defaults, and both methods with the same bodies, and
    a convention implemented in two places drifts apart.
    """

    adb: AdbController
    display: DisplayTarget
    # Asked between whole units of work, never inside one: a unit abandoned
    # halfway leaves the game on a screen the next run has to dig itself out of.
    # What a unit is belongs to each loop — a donation here, an opponent there.
    should_stop: Callable[[], bool] = lambda: False

    def _tap(self, point: tuple[int, int]) -> None:
        self.adb.tap(point[0], point[1], self.display)

    def _after_tap(self, point: tuple[int, int], label: str) -> bytes:
        """Tap, let whatever it opens finish opening, and hand back what is there."""
        self._tap(point)
        time.sleep(MENU_SETTLE)
        return self._frame(label)

    def _frame(self, label: str) -> bytes:
        """One capture of the game's display, recorded under `label` when the run is."""
        return self.adb.screenshot(self.display, label)

    def read_storages(self) -> tuple[World | None, VillageStock | None, int | None]:
        """Which village is on screen, what its storages hold and the gem count, in one capture.

        All in one place because the rest depends on the world: the two
        villages read through different readers, and `read_stock` on the
        builder base reports its gems bar as dark elixir. None for the world is
        a frame that is not a village at all, which is a different answer from a
        village whose bars this frame could not resolve. The gems are read only
        where the storages read (`GEMS_LEFT`).
        """
        png = self._frame("stock")
        world = current_world(png)
        if world is None:
            return None, None, None
        held = (read_stock if world == "day" else read_builder_stock)(png)
        return world, held, None if held is None else read_gems(png, world)

    def read_ceilings(self, world: World) -> StorageCapacity | None:
        """What this village's storages hold when full, read off their own tooltips.

        **A partial read is thrown away rather than kept**, which is the whole
        reason this is a method and not a loop at the call site. Every one of
        these taps can be swallowed — a tooltip still animating in, a panel over
        the bars, a village the game had not finished painting — and a
        `StorageCapacity` holding some of its rows is worse than none in both
        directions. Empty, it watches nothing, so an overnight run farms straight
        past full storages and throws the loot away. Partial is worse still: gold
        and elixir failing while dark reads its 370 000 leaves a run standing
        down the moment dark passes 90% with the two big storages nearly empty.

        **The builder base's third row is never tapped.** That village has no
        dark elixir; what sits at that y is its gems bar, and the green + beside
        the number opens the shop. Two rows there is not a limitation — a
        resource with no ceiling is left out of every comparison, which is
        exactly right for one that does not exist.

        A row that reads nothing is left alone rather than tapped shut: the one
        way to read nothing on a village that has the bar is a tap that closed
        a tooltip already open (the builder base's own, a toggle, or on the
        home village the one above, whose panel covers this bar), and the next
        attempt then opens it.

        **A row that fails both tries can leave a tooltip up**, its own or the
        one above, and the panel hangs over the green + buttons `current_world`
        reads the village off (the home village's dark tooltip both of its own,
        the builder base's either of its one). So a failed read ends by asking
        the frame which tooltip is open (`open_tooltip`) and shutting that one.
        """
        rows = ("gold", "elixir", "dark") if world == "day" else ("gold", "elixir")
        found: dict[str, int] = {}
        for row, name in enumerate(rows):
            for _ in range(CAPACITY_TRIES):
                self._tap((STOCK_BAR_X, STOCK_BAR_Y[row]))
                time.sleep(TOOLTIP_SETTLE)
                held = storage_capacity(self._frame(f"capacity-{name}"), row)
                if held is None:
                    continue
                found[name] = held
                self._shut_tooltip(world, row)
                break
        if len(found) < len(rows):
            logger.warning(
                "Only %d of %d storage ceilings read (%s)", len(found), len(rows), found or "none"
            )
            left = open_tooltip(self._frame("capacity-after"))
            if left is not None:
                logger.info("Row %d's tooltip is left over the village; shutting it", left)
                self._shut_tooltip(world, left)
            return None
        logger.info("Storage ceilings read as %s", found)
        return StorageCapacity(**found)

    def _shut_tooltip(self, world: World, row: int) -> None:
        """Put away the tooltip open under this row's bar (`TOOLTIP_DROP`)."""
        drop = TOOLTIP_DROP if world == "day" else 0
        self._tap((STOCK_BAR_X, STOCK_BAR_Y[row] + drop))
        time.sleep(TOOLTIP_SETTLE)


class GameRunner(ScreenRunner):
    """Captures, taps, and getting back to a village that can be tapped."""

    # Whether a village has ever read on this runner, which is what says the game
    # has finished starting. Cleared when a dropped session is logged in again,
    # since its reload is the one moment a launch can be under way again.
    _seen_village: bool = PrivateAttr(default=False)
    # Whether the camera has been put back this run. Cleared alongside the flag
    # above and for the same reason: a reloaded game does not come back at the
    # zoom everything was measured at.
    _settled: bool = PrivateAttr(default=False)
    # Whether `_home` gave up because the game is on the builder base, which is
    # the one reason for no village that a report names on its own.
    _on_night: bool = PrivateAttr(default=False)

    def _lost(self) -> Literal["on_night", "no_village"]:
        """Why the first `_home` found nothing to work on, as a report names it."""
        return "on_night" if self._on_night else "no_village"

    def _settle_zoom(self, world: World | None) -> None:
        """Put the camera back at the far zoom, once per village these loops see.

        **Every one of these loops taps buildings by screen coordinate**, and
        those were measured at a free scenery's far zoom limit, which
        `park_camera` also brings a bought one back to. A camera that has
        drifted off that zoom sends all of them somewhere else, and the failure
        is silent: a tap lands on the ground and the loop simply reports that
        nothing opened.

        The camera does drift. Whatever moves it has not been pinned down, and
        `AttackRunner` answers the same problem the same way, for the same
        reason: the game reports no zoom level and reading one off a frame was
        defeated twice, while zooming out past the limit costs nothing. So this
        asks rather than checks.

        Once per run, and **before the first storage read rather than after
        it**, because the storages are one of the things a drifted camera
        breaks. The bars are translucent where they are not full, so a bright
        enough background bleeds through and fills the gaps *between* the
        digits: measured on the home village at a zoomed-in camera, one of
        seven pan positions put the map's shoreline behind an elixir bar
        standing at 45%, and the 779 of 10 779 278 came through as a single
        55 px span — too wide to be a glyph, so the row answered NOT_A_GLYPH
        and `read_stock` answered None on a frame whose three numbers were
        perfectly legible to the eye. Hung off a successful read, this is the
        one step that would have fixed that camera and the only step that never
        runs on it — `_home` answers None with `back`, a clear village answers
        `back` with 確定退出遊戲嗎, the dialog gets 取消, and the run spends
        `HOME_TRIES` going round that circle before reporting a village it
        could not get back to.

        **It is the loot panel's bright-theme failure arriving from the other
        side, and it got both answers.** There the ink floor had to be raised
        (`_lit_floor`), because an opponent's village theme is not ours to
        choose. This camera is, so the view was fixed first; the reader was
        fixed later as well, when `STOCK_BAR_SATURATION` left that pale
        shoreline out of the ink and the frame above read its numbers. The
        settle stays, since bright ground that is not pale can still fill the
        gaps.

        **So the village test here is `current_world` as well as the storages,
        and widening it is the point rather than swapping it.** The + buttons
        in the corner are UI at a fixed place and do not care where the camera
        is; but they miss villages of their own, a storage tooltip left over
        them among them, and those the storages read. Either reading is a
        village, and a village is where this runs. `_settle_game` already opens
        the attack loop off `current_world`, which is why the six commands that
        skip it could not recover.

        **But the two readings do not settle the same half.** Either says this
        is a village, so either is enough for the pinch; only `current_world`
        says *which* village, and a park has to be told, because the two maps clamp
        in opposite corners. So a frame the storages alone recognised gets the
        scale and keeps whatever position it had — see the branch below.

        A pinch on every `_home` would only be spending three seconds to
        confirm what this one already settled.

        **The pinch settles the scale and the park settles the position**, which
        used to be one thing and was not: the far zoom was taken to centre the
        village as well, and measured it does not move the camera at all. Every
        coordinate below this line is aimed at the map, so without the park they
        were valid only until something moved the camera — which is silent, and
        which every crossing, every stray swipe and every session that looked at
        something up close does. **Both are `park_camera`'s now**, because its
        own walk is only bounded at the far zoom and it is the one that has to
        know that.
        """
        # **A village nobody could name gets the scale and not the position.**
        # The two maps clamp in opposite corners, so a park has to be told which
        # village it is pushing, and the one branch that reaches here with no
        # world is the one where `current_world` answered None and `read_stock` —
        # which cannot tell the two villages apart — is the only test left.
        # Picking a side there is a coin flip that runs the builder base away
        # from the one corner its boat and its 聖水車 are moored at. The pinch is
        # still gated on a village, since its fingers land on whatever is drawn
        # under them (`view`); it is the swipe that needs the village named.
        if world is None:
            logger.warning(
                "The storages read but the corner's + buttons did not place the village; "
                "zooming out without parking"
            )
            self.adb.zoom("out", ZOOM_PINCHES, COC_PACKAGE, self.display)
            return
        # **The answer is not acted on, and `_settled` is set either way.** A
        # park that fell short leaves the taps after it worse rather than unusable,
        # and `_home` re-enters this on every one of its `HOME_TRIES` while
        # `_settled` is False — so returning here without setting it would spend
        # twenty full parks, minutes of swiping, on the one path that cannot
        # check a stop. The warning is in the log where a reader will find it.
        park_camera(self.adb, self.display, world)

    def _put_camera_back(self, world: World | None) -> None:
        """The settle, once a run, off whichever reading recognised the village.

        **Two callers because either reading can be the one that recognises
        it.** `current_world` is the one that survives a drifted camera, which
        is why `_home` asks it first — but it misses villages of its own, a
        tooltip left over its + buttons among them, and those the storages read.
        Gated on `current_world` alone, such a frame hands its caller a stock
        with the camera never put back, and every caller reads a returned stock
        as the measured coordinates being valid now. The settle would then land
        at whatever `_home` came next, moving the map after the points the loop
        is tapping were already chosen.
        """
        if not self._settled:
            self._settle_zoom(world)
            self._settled = True

    def _relogged(self, png: bytes) -> bool:
        """Log a dropped session in again, unless another device took it; False where none was dropped."""
        if not idle_disconnected(png):
            return False
        refuse_taken(png)
        logger.info("The session was dropped; logging in again")
        self.display = relogin(self.adb, self.display)
        self._seen_village = False
        self._settled = False
        return True

    def _cleared(self, png: bytes) -> bool:
        """Answer a dialog with 取消, shut the build panel or a promotion, tap a reward chest open, or leave the search screen.

        Both are pressed rather than backed out of: 取消 is the harmless answer
        to every dialog the game raises, and `back` leaves the build panel up,
        measured on the builder base, where its own X shuts it. LDPlayer's 儲值
        promotion sells for real money, so its X is the one press it gets.
        """
        dialog = game_dialog(png)
        if topup_ad(png):
            logger.info("LDPlayer's top-up promotion is over the game; pressing its X")
            self._tap(TOPUP_CLOSE)
        elif dialog is not None:
            logger.info("A dialog is covering the village; answering 取消")
            self._tap(dialog.cancel)
        elif build_panel_open(png):
            logger.info("The build panel is over the village; pressing its X")
            self._tap(PANEL_CLOSE)
        elif reward_chest(png):
            logger.info("A reward chest is over the village; tapping it open")
            open_chest(self.adb, self.display)
        elif star_claim(png):
            claim_star_bonus(self.adb, self.display)
        elif home_search(png):
            logger.info("The game is on the search screen; pressing its 回營")
            self._tap(SEARCH_HOME)
        else:
            return False
        time.sleep(BACK_SETTLE)
        return True

    def _home(self) -> VillageStock | None:
        """The village's storages, once nothing is covering the village any more.

        The storage bars double as the check that the home village is up at all:
        `read_stock` answers None for every other screen, which is exactly what a
        tap that opened a barracks needs to be told.

        **`back` is only ever pressed on a frame that is not a clear village**,
        and that restriction is the whole reason this is not three lines.
        Measured live: on the home village `back` raises 確定退出遊戲嗎 — with a
        building menu open as readily as without — and that dialog is drawn as
        the same panel with 確定 in the same green in the same pixels as the one
        that pays for an upgrade. A frame that reads as nothing at all is
        therefore never a clear village, whatever else it turns out to be.

        **How long it is worth waiting on one depends on whether the game has
        finished starting**, and `_seen_village` is what says so. Before the
        first village reads, an unreadable frame is far more often a launch still
        under way than a panel, so it is waited on. After one has, a launch is
        over and the frame is a panel, so `back` goes in at once; see the
        constants above for what the old blanket patience cost.

        The two overlays are cleared rather than read past, because each dims
        the whole screen enough to stop the storage bars reading even though they
        stay perfectly legible to the eye. A dialog gets 取消 — any dialog, since
        the only one that can be standing here is that exit prompt and 取消 is
        the harmless answer to every other one the game raises too. A dropped
        session is logged in again (`relogin`). One another device took is
        refused instead (`refuse_taken`).
        """
        night = False
        for attempt in range(HOME_TRIES):
            # Ahead of the frame and not only of `back`: LDPlayer's launcher
            # reads as a dropped session, whose re-login taps it and restarts
            # the game.
            if game_left(self.adb, self.display):
                return None
            png = self._frame("home")
            if self._relogged(png) or self._cleared(png):
                continue
            # Waited on whether or not a village has been seen: a session the
            # server dropped mid-run reloads from here, and a `back` pressed at
            # it is aimed at nothing. The patience is still `HOME_TRIES`, since
            # these loops are single passes measured in seconds; the attack
            # loop is the one that waits a whole outage out.
            if loading_screen(png):
                logger.info("The game is on its loading screen; waiting for it")
                time.sleep(LOAD_WAIT)
                continue
            # **The game reopens on whichever village it was closed on**, and
            # every loop that reaches this method is the home village's own —
            # its collectors, its clan castle, its storages. Nothing below
            # could tell the difference: `read_stock` answers on the builder
            # base as readily, reading its gems bar as dark elixir, so a run
            # that arrived there would tap the wrong map and report it as an
            # ordinary empty one.
            #
            # **It stops there rather than sailing**, because no command sails
            # on its own: crossing is `ai_coc world --day` / `--night`, so whoever started a
            # command knows which village it left the game on. This used to
            # cross, which moved the game to the other village under five
            # commands without any of them saying so. Two readings in a row
            # before giving up, since this ends the run and one frame is not
            # enough to end a run on.
            world = current_world(png)
            if world == "night":
                if night:
                    logger.warning(
                        "The game is on the builder base and this works on the home village; "
                        "`ai_coc world --day` changes villages"
                    )
                    self._on_night = True
                    return None
                night = True
                continue
            night = False
            # Before the read and not after it: see `_settle_zoom` for the
            # camera that makes the storages unreadable and for why nothing
            # below this line can recover from one.
            if world is not None and not self._settled:
                self._put_camera_back(world)
                continue
            # **Not off a battle**, whose screen has drawn the same storage bars
            # in the same place since the 2026-10 overhaul: read as the village,
            # every tap after it would land on the battlefield with a card up.
            stock = read_stock(png) if world == "day" or not in_battle(png) else None
            if stock is not None:
                self._put_camera_back(world)
                self._seen_village = True
                return stock
            if not self._seen_village and attempt < LOADING_PATIENCE:
                time.sleep(LOAD_WAIT)
                continue
            self.adb.back(self.display)
            time.sleep(BACK_SETTLE)
        logger.warning("Never got back to a village that could be tapped")
        return None
