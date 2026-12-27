"""Search home village opponents for their scout screens, and attack none of them.

The frames are a dataset the user may train a building detector on: each
opponent's scout screen once the attack loop would believe its loot panel,
kept whole and lossless under a name of its own, with a journal line naming
it and the loot on offer.
"""

from __future__ import annotations

import time
import logging
from pathlib import Path

from pydantic import PrivateAttr

from ai_coc.models import (
    World,
    LootOffer,
    ScoutKept,
    ScoutReport,
    ScoutOutcome,
    VillageStock,
    AttackOutcome,
)
from ai_coc.ui.attack import (
    FIND_MATCH,
    ARMY_ATTACK,
    NEXT_TARGET,
    SEARCH_PATIENCE,
    UNREADABLE_OPPONENTS,
    AttackRunner,
    GameLeftError,
)
from ai_coc.ui.runner import SessionTakenError
from ai_coc.adapters.adb import AdbControlError
from ai_coc.parsers.scout import read_stock

logger = logging.getLogger(__name__)

# Searches in a row that may end with nobody on screen before the run gives up.
# Not measured: an attack series rests and tries again forever, and a batch of
# frames has nobody waiting on it.
SEARCH_MISSES = 3
# Frames in a row that may fail to write before the run gives up: every one is a
# search fee paid for nothing. One failure is said and the run goes on.
WRITE_FAILURES = 3

# What the attack menu not opening says, as this run's outcome; anything else is
# `no_attack_menu`.
STUCK: dict[AttackOutcome | None, ScoutOutcome] = {
    "other_village": "on_night",
    "stopped": "stopped",
    "server_loading": "server_loading",
    "server_flapping": "server_flapping",
}


class ScoutCollector(AttackRunner):
    """Searches the home village's opponents and keeps each one's scout screen, deploying nothing.

    **The attack loop's search, without its battle.** The way in, the wait for
    an opponent, what counts as the panel having finished painting and the
    way out through 結束戰鬥 are all `AttackRunner`'s, so a frame is kept on
    exactly the screen `_run_day` would weigh. Nothing here selects a card.

    **A countdown that runs out is waited out**, the one way into a battle a
    scout screen has: the game starts it with nothing deployed, and
    `_wait_out_battle` sits it through to the result screen and leaves by
    回營, as the attack loop does with any battle. Pressing 放棄 would be
    quicker and is not done, since its 結束戰鬥？ dialog is a press nothing
    here has been measured on.

    **The gold is read off every frame**, the village's own bars, which the
    scout screen draws too (`read_stock` read them on 47 of the 48 scout
    frames the logs held on 2026-11-29), so a search is pressed only while it
    leaves `keep_gold`. A search can cost more than the one press: `_scout`
    presses 下一個 itself on an opponent whose loot will not read, up to
    `UNREADABLE_OPPONENTS` in a row, so a search is judged with room for that
    many fees more, and `_swapped` counts them so a reading is shared among
    every fee since the last. The fee is learnt from the first drop, so the
    first search is judged on the gold alone and can end under the floor.
    A frame whose gold will not read paid at the last fee; one before any fee
    was seen leaves the gold unknown, which a floor stops on.

    **The bars count up from nothing as an opponent's screen paints**: on the
    live check of 2026-11-29 one kept frame had all three at 81.4% of their
    values, and read as nothing. One that does read gives itself away by its
    elixir or dark, which no search spends (`_read_gold`).

    **Leaving is confirmed**: 結束戰鬥 is pressed until the village is back
    (`_end_search`), and a run that could not get it back says so
    (`ScoutReport.stranded`), since the scout screen it stood on starts a
    battle when its countdown ends.
    """

    world: World | None = "day"
    folder: Path
    # The run directory's name, which every frame's name starts with.
    prefix: str
    count: int
    keep_gold: int = 0

    _saved: int = PrivateAttr(default=0)
    _forced: int = PrivateAttr(default=0)
    _unwritten: int = PrivateAttr(default=0)
    _failed_row: int = PrivateAttr(default=0)
    _gold_before: int | None = PrivateAttr(default=None)
    _gold: int | None = PrivateAttr(default=None)
    # The last storages believed, which a frame still counting up reads under.
    _held: VillageStock | None = PrivateAttr(default=None)
    _fee: int = PrivateAttr(default=0)
    # `_swapped` as the last reading left it.
    _swaps_seen: int = PrivateAttr(default=0)
    _stranded: bool = PrivateAttr(default=False)

    def collect(self) -> ScoutReport:
        """Keep frames until `count`, the gold floor or a stop ends the run, and say which."""
        try:
            outcome = self._collect()
        except SessionTakenError:
            outcome = "session_taken"
        except GameLeftError:
            outcome = "game_left"
        except AdbControlError:
            logger.warning("The emulator stopped answering", exc_info=True)
            outcome = "emulator_silent"
        logger.info(
            "Kept %d scout frame(s) in %s; the run ended %s", self._saved, self.folder, outcome
        )
        return ScoutReport(
            outcome=outcome,
            folder=self.folder,
            saved=self._saved,
            gold_before=self._gold_before,
            gold_after=self._gold,
            forced=self._forced,
            unwritten=self._unwritten,
            stranded=self._stranded,
        )

    def _collect(self) -> ScoutOutcome:
        """Search after search, each run through opponent by opponent until something ends the run."""
        misses = 0
        first = True
        while True:
            if self.should_stop():
                return "stopped"
            home = self._open_attack_menu()
            if home is None:
                return STUCK.get(self._stuck, "no_attack_menu")
            self._read_gold(read_stock(home), pressed=0)
            if first:
                self._gold_before, first = self._gold, False
            if (short := self._short_of_gold()) is not None:
                self.adb.back(self.display)
                return short
            self._tap(FIND_MATCH)
            time.sleep(2)
            self._press(ARMY_ATTACK)
            kept = self._saved
            ended = self._search()
            if ended is None:
                misses = 0
                continue
            if ended != "no_opponent" or self._stranded:
                return ended
            # Only searches that found nobody at all count toward giving up.
            misses = 0 if self._saved > kept else misses + 1
            if misses >= SEARCH_MISSES:
                return ended

    def _search(self) -> ScoutOutcome | None:
        """One search: keep each opponent's frame and ask for the next; None to search again after a battle a countdown forced."""
        leaving: LootOffer | None = None
        self._offered = False
        while True:
            scouted = self._scout(SEARCH_PATIENCE, leaving=leaving)
            if scouted is None:
                self._stranded = not self._give_up_search()
                return "no_opponent"
            view, png = scouted
            if view is None:
                self._leave()
                return "unreadable"
            # The same opponent once `NEXT_SETTLE` has passed is the tap having
            # missed: its frame is kept already and no fee was paid.
            new = view.loot != leaving
            if not new and view.can_skip:
                self._tap(NEXT_TARGET)
                continue
            if new:
                gold = self._read_gold(read_stock(png), pressed=1)
                self._keep(png, view.loot, gold)
            if not view.can_skip:
                logger.info("The countdown ran out; waiting the battle out with nothing deployed")
                self._forced += 1
                self._wait_out_battle(view.loot)
                # Back on the village, where the frame it kept may have been the last asked for.
                return self._ended()
            if (ended := self._ended()) is not None:
                self._leave()
                return ended
            self._tap(NEXT_TARGET)
            leaving = view.loot

    def _read_gold(self, held: VillageStock | None, pressed: int) -> int | None:
        """Take a frame's storages, `pressed` being the searches this run pressed for since the last reading, and answer the gold believed off it.

        The fees since the last reading are those and the ones `_scout`
        paid on its own, and the drop is shared among them. An unread frame
        paid them at the last fee; before any fee has been seen, what it paid
        is not known, and neither is the gold.

        **A search costs gold and nothing else**, so a frame whose elixir or
        dark reads lower than the last is the bars still counting up, and
        its gold is not believed: on 2026-11-30 one read all three at 93.2%
        of the village's (gold 27 012 361 against 28 969 400) and was
        reported as a fee of nearly two million.
        """
        last = self._held
        if (
            held is not None
            and last is not None
            and (held.elixir < last.elixir or held.dark < last.dark)
        ):
            logger.info(
                "The village's bars are still counting up (elixir %d, dark %d against %d, %d); "
                "that gold is not believed",
                held.elixir,
                held.dark,
                last.elixir,
                last.dark,
            )
            held = None
        paid = pressed + self._swapped - self._swaps_seen
        self._swaps_seen = self._swapped
        if held is None:
            if self._gold is not None and paid:
                self._gold = self._gold - self._fee * paid if self._fee else None
            return None
        self._held = held
        if self._gold is not None and paid and held.gold < self._gold:
            self._fee = (self._gold - held.gold) // paid
        self._gold = held.gold
        return held.gold

    def _leave(self) -> None:
        """Leave the opponent on screen through 結束戰鬥, remembering when no village came back."""
        self._stranded = not self._end_search()

    def _short_of_gold(self) -> ScoutOutcome | None:
        """Why the next search may not be paid for, or None when it may."""
        if not self.keep_gold:
            return None
        if self._gold is None:
            logger.warning("The village's gold would not read, so the floor cannot be kept")
            return "gold_unread"
        # The press, and the opponents `_scout` may skip on its own after it.
        cost = self._fee * (1 + UNREADABLE_OPPONENTS)
        if self._gold - cost < self.keep_gold:
            logger.info(
                "Gold %d less up to %d for a search leaves under the %d kept; no more searches",
                self._gold,
                cost,
                self.keep_gold,
            )
            return "gold_floor"
        return None

    def _ended(self) -> ScoutOutcome | None:
        """What ends the run on this opponent, or None to ask for the next."""
        if self._saved >= self.count:
            return "collected"
        if self._failed_row >= WRITE_FAILURES:
            return "unwritable"
        if self.should_stop():
            logger.info("Stop requested; leaving the search")
            return "stopped"
        return self._short_of_gold()

    def _keep(self, png: bytes, loot: LootOffer, gold: int | None) -> None:
        """Write one frame under the run's name and its number, and put it on the journal."""
        path = self.folder / f"{self.prefix}-{self._saved + 1:04d}.png"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            path.write_bytes(png)
        except OSError:
            self._unwritten += 1
            self._failed_row += 1
            logger.warning("Scout frame %s would not write", path, exc_info=True)
            return
        self._saved += 1
        self._failed_row = 0
        logger.info(
            "Kept %s (%d of %d)",
            path,
            self._saved,
            self.count,
            extra={"journal": ScoutKept(frame=path, loot=loot, gold=gold)},
        )
