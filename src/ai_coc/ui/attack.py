"""One pass of 攻擊 → 偵察 → 進攻或跳過 → 回營.

Deliberately outside the Gemini agent loop. The scout screen expires after 30
seconds and takes the 下一個 button with it, which a vision call per candidate
does not reliably fit inside, and every opponent that is skipped anyway would
still have been paid for. Screen reading is `parsers.scout` instead.
"""

from __future__ import annotations

import os
import math
import time
from typing import TYPE_CHECKING
import logging
from pathlib import Path
from datetime import datetime, timedelta
import itertools
from contextlib import suppress
from collections import Counter

from pydantic import Field, PrivateAttr

from ai_coc import plans
from ai_coc.models import (
    World,
    CardRow,
    Lattice,
    IdleRole,
    TileSpan,
    BattleRow,
    LootOffer,
    NightPlan,
    ScoutView,
    TileFlank,
    TilePoint,
    AttackPlan,
    AttackStep,
    CartReport,
    ScreenKept,
    StarsReset,
    PlannedDrop,
    ScreenPoint,
    AttackReport,
    VillageStock,
    AttackOutcome,
    PlannedTactic,
    LootThresholds,
    ScreensSummary,
    StorageCapacity,
    ThresholdWaiver,
)
from ai_coc.prompts import PROMPTS
from ai_coc.ui.world import uncovered, collect_cart
from ai_coc.constants import COC_PACKAGE
from ai_coc.ui.runner import ScreenRunner, SessionTakenError, relogin, refuse_taken
from ai_coc.adapters.ai import GeminiClient
from ai_coc.adapters.adb import TAP_GAP, ZOOM_PINCHES
from ai_coc.parsers.home import plate_count, stars_reset_in
from ai_coc.parsers.field import view_shift
from ai_coc.parsers.scout import (
    PANEL_DRAWN_BRIGHTNESS,
    NIGHT_COUNT_WHITE_RATIO,
    in_battle,
    card_count,
    live_cards,
    panel_peak,
    read_scout,
    read_stock,
    battle_over,
    card_groups,
    field_units,
    battle_speed,
    battle_stars,
    card_drained,
    freeze_cards,
    skip_offered,
    army_strength,
    counted_cards,
    loading_screen,
    selected_cards,
    attack_menu_open,
    idle_disconnected,
    night_attack_menu,
    read_builder_stock,
    searching_opponent,
)
from ai_coc.parsers.world import current_world
from ai_coc.parsers.ground import refused_depth
from ai_coc.adapters.ground import read_field
from ai_coc.parsers.boundary import PLAYFIELD, DEPLOY_BOUND, VILLAGE_CENTRE, village_box

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    import numpy as np

    from ai_coc.models import MapSide, LatticeGap

logger = logging.getLogger(__name__)

# Every coordinate is the 1600x900 layout, the one every tap here assumes.
HOME_ATTACK = (105, 830)
FIND_MATCH = (272, 665)
ARMY_ATTACK = (1411, 803)
NEXT_TARGET = (1450, 630)
END_BATTLE = (118, 670)
RETURN_HOME = (798, 768)
SPEED_UP = (1535, 510)

# The builder base's own way into a battle, which is two buttons where the home
# village's is three: its 攻擊 sits in the same corner and opens 開始進攻, whose
# 立即尋找 goes straight to the matchmaker. There is no scout screen at all —
# no loot to read, nothing to skip, and no search fee to weigh, because the
# opponent is whoever the matchmaker pairs you with.
NIGHT_FIND = (1187, 592)
SEARCH_CANCEL = (798, 786)

# **The builder base matches you against a live player**, so the wait is for
# somebody else to be looking too rather than for a server to answer. Measured
# here, one search took five and a half minutes; the player says that is rare.
# So a search that drags is cancelled and started again rather than sat out —
# a fresh one gets a fresh pass over whoever is queueing now — and the state is
# read throughout, because a stop that takes minutes to show reads as one that
# did nothing.
#
# **The home village's search waits as long, and is sat out rather than
# cancelled** (`run`): walking away from 正在搜尋對手 leaves the game to find an
# opponent alone and run its countdown into a battle nothing is deployed in. At
# the 30 s it used to get, that happened twice in 30 minutes on 2026-11-16, the
# day town hall 19 opened, with searches of 38 s and more.
SEARCH_PATIENCE = 150
SEARCH_ATTEMPTS = 4
SEARCH_POLL = 3.0

# The counters `--until-idle` watches, in the order they are read, and what
# each one standing idle ends the series as.
FREED: dict[IdleRole, AttackOutcome] = {"builder": "builder_free", "lab": "lab_free"}

# How often the machine is offered its ability, and how often the loop looks at
# the battle while doing so. **The builder base's machine recharges instead of
# firing once**, so there is no moment to schedule and no per-hero clock to
# plan: the card is simply tapped for the whole battle and the game takes the
# taps that are ready. A tap on a card whose unit is not out selects the card
# and does nothing else, so this is safe on a machine the boundary refused as
# well.
#
# Measured over three recorded nights, about thirty battles: the ability is
# ready the moment the machine lands, one tap fires it, the bar the game draws
# over the card then refills over about 14 s, and a tap during the refill
# changes nothing — the bar grew monotonically through a tap every 3.5 s on
# every battle. So the tap is cheap to repeat (one shell round trip, about
# 50 ms) and only the capture is worth pacing: a frame every `ABILITY_POLL` to
# see whether the stage is over, a tap every `ABILITY_TAP` in between, which
# takes the gap between the ability being ready and being fired from up to a
# whole poll to under a second.
ABILITY_POLL = 3.0
ABILITY_TAP = 1.0

# How many times one attack can put an army down. The second is the stage the
# game opens after a first attack takes the whole base, sending what survived
# against the opponent's other, smaller one. Nothing here predicts it — the loop
# asks whether it is back on a village after each stage, so it plays whatever it
# is offered rather than modelling when the offer comes.
NIGHT_PHASES = 2

# How many builder base battles go by between trips to its elixir cart, and the
# one schedule every trip there keeps: the first round of a run goes, and then
# every this many battles. The trip empties the cart into the storages while
# they have room and reads how full it is once they have none, which is the
# reading a full village's stop is decided on. Five because the cart holds
# 1 600 000 and one battle has paid up to 220 000 into it, so seven would risk
# it capping out while the storages still had room; the cost of the stretch is
# that a village whose cart has just filled plays up to four battles more.
CART_EVERY = 5

# Trips one visit may take to the builder base's cart before the storages decide
# the stop alone, as they did before the cart counted. One miss is not rare
# enough to end a run on — 2 of the 110 trips logged on this machine tapped all
# three spots without opening it — and a cart that never reads must not keep a
# run of full storages farming for ever. Three is the line `commands` already
# draws for an emulator that stops answering.
CART_LOOKS = 3

# Card positions come from the frame rather than a constant, because the row
# depends on the army. Cards are then emptied in passes: `live_cards` reports
# which ones are done, so the passes stop as soon as the cards are empty rather
# than running a tap count guessed up front.
#
# A pass used to drop four per card and there used to be ten of them, which read
# as cautious and was the opposite. A pass costs a settle and a capture whatever
# it carries, so four-at-a-time meant a twelve-giant card took three passes and
# nine seconds of overhead to put down nine seconds' worth of troops; measured,
# the whole troop deployment took 37 seconds and still left a card holding
# something.
#
# **A pass now walks the line twice, so one pass empties the card.** At one
# circuit it was the card that decided: measured on a live row of x9 dragons and
# x16 balloons, the first pass emptied the dragons and left four balloons, which
# went down in a second pass **1.4 seconds later** — a settle, a capture and a
# decode after the rest of the army. Four balloons arriving on ground the push
# has already left are four balloons on their own, and balloons are slow.
#
# **Which way this cuts depends on the army, so both directions are measured.**
# A tap costs `TAP_GAP` plus its own `input` exec, about 0.062 s, and a pass
# boundary costs 1.4 s whatever it carries. On that dragon-and-balloon row the
# old shape spent 1.66 s + 1.4 s + 0.85 s = 3.91 s reaching the last troop and
# the new one spends 3.15 s, so it is **0.76 s faster** as well as unbroken. On
# an army of four cards none holding more than twelve — the hog-rider and giant
# rows this file's other comments describe — the first circuit already emptied
# every card, so the second is 0.74 s per card of tapping into nothing and the
# deployment runs about 3 s longer.
#
# **That trade is now only paid by a card whose corner will not read.** A
# counted card says what it holds, so `_spread_troops` taps that many plus one,
# and this figure is what a card the artwork swallowed falls back to. Measured on a row of x9,
# x3 and x2, that is 34 taps rather than 75. Which corners read was measured
# too: of those three, the two on blue plates came back 3 and 2, and the pale
# one merged its `x` into the background — one 25 px span matching no
# character — which is why the fallback has to stay. `DEPLOY_PASSES` is behind
# all of it for a card bigger than two circuits.
#
# An over-tap on a card that has just emptied costs nothing beyond its own
# 0.062 s: the selection clears with the card, so the taps that follow land on
# ground with nothing selected.
CARD_ROW_Y = 800
DROPS_PER_PASS = 24
# The most taps a counted card is given in one go, its count plus one up to
# this. It was `DROPS_PER_PASS`, which split the user's 44 valkyries into a
# pour and a second pass after a frame read (2026-12-01, run valk-test1); he
# wants a card emptied in one go, and 50 holds a card of 49. It is still a
# ceiling because `card_count` fails high: the same x12 has read 121, and
# capped here that is about 3 s of tapping rather than 7.6.
CARD_TAPS = 50
DEPLOY_PASSES = 6
# How many points along the line each tap of a pass moves. Coprime with
# LINE_POINTS, so a pass still visits every point exactly once and a full card
# lands exactly where it used to — what changes is that consecutive taps are
# five points apart rather than neighbours.
#
# It used to be one, and a card holding fewer troops than a pass has taps then
# emptied into a huddle at whichever point it started on. Three baby dragons
# went down 41 px apart that way, and a baby dragon rages only while no other
# air troop is within about three and a half tiles — 84 px across at this
# camera — so all three sat in each other's way and not one of them ever raged.
# At this stride they land 208 px apart. Two headhunters had the same problem
# and the same fix; a full card of twelve hog riders is unaffected either way.
DROP_STRIDE = 5

# Lines just outside the deployment boundary on each flank, used when there is
# no plan or the line it drew crosses the village. A drop inside the boundary is
# refused, and a named side maps onto a line already known to be outside it.
DEPLOY_LINES = {
    "top_left": ((600, 110), (230, 380)),
    "top_right": ((1000, 110), (1370, 380)),
    "bottom_left": ((230, 430), (600, 660)),
    "bottom_right": ((1370, 430), (1000, 660)),
}
DEPLOY_START, DEPLOY_END = DEPLOY_LINES["top_left"]
LINE_POINTS = 12
# How many lines the builder base spreads its army over on its preset flank,
# each a `PUSH_STEP` further out than the last; a battle whose lattice places
# the troops pours them along that one tile line instead, as the home village
# does (the user, 2026-12-14). One line on the preset flank puts the whole army
# in single file: measured on a recorded round, six troop cards emptied onto
# the twelve points of one 458 px flank, about two troops a point and every one
# of them within a splash radius of its neighbour. Three lanes turn that line
# into a 140 px band over the same ground, which is 36 places to stand rather
# than 12.
#
# Outwards rather than inwards, because inwards is the base: a drop inside the
# boundary is refused, and a refused tap does not spend the troop — so a lane
# the base has grown over costs the next tap rather than the unit, and the card
# empties into whichever lanes the game will take.
NIGHT_LANES = 3

# One bottle's own footprint, which is what tells two of them apart. Rage covers
# 5 tiles, and the 44x44 map spans about 1040x605 px here, so a tile is roughly
# 24x12 and the footprint is a 240x120 ellipse rather than a circle: the board is
# isometric, so vertical spacing is half the horizontal. Two overlapping rages
# waste one, which is the pitch `plans/day_flat.json` lays its grid out at, and
# naming it is what lets a planned point be measured against the same ellipse.
RAGE_SPAN = (240, 120)
# How many bottles a rage card is taken to hold when its own `xN` corner will
# not read. It is what day_flat.json's grid carries, so a card the artwork
# swallowed is asked for as many points as the fallback tactic can place.
RAGE_BOTTLES = 8
# How far past the edge of a footprint a crowded bottle gets pushed. Exactly to
# the edge is what the geometry asks for, but the answer is rounded back to a
# whole pixel, and half a pixel of that is enough to leave the point a hair
# inside — which pushes it again, to the same place, until the attempts run out
# and it is dropped after all. A hundredth of a footprint is 2 px across and 1 px
# down: far too little to matter on the ground, and more than rounding can undo.
NUDGE_CLEARANCE = 1.01
# One push can walk a point into the next bottle along, so it is offered again.
# The planner's own too-tight 2x2 opening into a proper one takes three.
NUDGE_ATTEMPTS = 8
# And how far the whole walk is allowed to carry it from where it was asked for,
# in footprints. Each push moves up to one, so without a ceiling eight of them
# compound: swept over 20 000 random point sets the worst case travelled 1531 px,
# which is the width of the screen and precisely the failure this replaced —
# a bottle covering ground nobody chose. One footprint is the honest limit,
# because past that it is no longer the planner's point at all, and a point that
# cannot be placed inside it is dropped rather than walked out there. The real
# plans need a fraction of it: replayed over 24 recorded rounds the furthest any
# point moved was 0.32 of a footprint.
NUDGE_REACH = 1.0

# How long a pause has to be before the loop will spend a frame inside it. A
# capture and its decode are about 0.9 s, and the reading of what the burst
# landed first gives the last drop `HERO_SETTLE`, 2.4 s together, so a shorter
# wait than this would be overrun by the very check it was hiding — and a check
# that pushes the next step late is the thing steps exist to avoid. Everything
# that needs a frame waits for a pause this long: the one reading of what the
# burst landed, and whether there is still a battle to play into. Some card
# slots sit exactly where the result screen draws 回營, so a tactic still
# tapping after a battle has ended is one walking itself out of the village.
CHECK_BUDGET = 2.5

# Between selecting a one-off card and placing what it holds, and it is now
# nothing. It was 0.6, then 0.15 on a live burst that put the siege machine and
# all four heroes on the field, and now 0 for the reason `TAP_GAP` is: the
# spacing the sleeps were guarding against turned out not to matter, measured on
# the builder base where five cards emptied on exactly four taps with no gap at
# all. What makes it safe here in particular is that `_drop_singles` reads the
# cards afterwards and offers another spot to whatever the game did not take, so
# a swallowed tap costs a retry rather than a hero.
SINGLE_DROP_DELAY = 0.0
# Selecting a spell opens a radius indicator that has to be up before a
# placement lands: measured live, 0.6 s goes through where the 0.1 a troop is
# happy with does not. Only the selection is slow, though — the card stays
# selected while it still holds something, so the rest of a card's spells follow
# as a fast burst.
SPELL_SELECT_DELAY = 0.6
SPELL_PLACE_GAP = 0.15

# A card takes a moment to show that it lost something. Measured live, a corner
# read by the first capture taken after the tap — which lands 0.86 s later,
# because a capture is 0.7 s of that on its own — had already repainted.
DROP_SETTLE = 0.5
# A hero's health bar is the slower of the two signals, and the expensive one to
# read early: a hero wrongly called refused has its card tapped again, which is
# its ability. This is the delay the five-in-one-burst measurement was taken at.
HERO_SETTLE = 1.5

# A village whose boundary reaches past the chosen line refuses every drop, and
# layouts vary far more than one line can allow for. So the line is pushed
# further from the middle when a whole pass lands nothing, staying inside the
# playfield the UI leaves free. The middle is the map's own, which is where the
# camera puts the village at the start of every battle.
SCREEN_CENTRE = VILLAGE_CENTRE
PUSH_STEP = 70
DEPLOY_ATTEMPTS = 5
# A tile is about 24x12 px here, so two drops closer together than this are the
# same drop. It is what tells a push that moved the spot from one that was
# clamped straight back onto it: measured live, four pushes in a row of a point
# already on the map's edge came back within two pixels of each other.
SPOT_APART = 20
# How near the spot a one-off card was just refused at a retry may sit before it
# is the same refused ground. On a written plan the heroes aim at the middle of the
# troops' line, as the machine did too, so the retry ladder's first rung, that middle, sat
# 20 px from the refused spot on three recorded rounds: refused again twice, and
# each cost a retry of about three seconds before a push out landed. The one rung
# further away, 52 px out, took all five cards the first time.
REFUSED_NEAR = 40
# How far inside the troops' line a siege machine or hero has to be aimed before
# `onto_line` moves it onto the line. Over eleven recorded rounds the spots 1 to
# 9 px inside all landed and refusals began at 13. The line is not the boundary,
# so there is no clean cut above that either — of 27 spots 41 px or more inside,
# 20 were refused and 7 landed, on two villages — but moving a spot that would
# have landed only puts it on ground the troops were just poured over.
ONTO_LINE_SLACK = 10
# And how far is too far to be the same flank. The refused spots sat at most
# 108 px inside the line; nothing measured where a hero the planner deliberately
# put elsewhere sits, so past this it is left where it was aimed.
ONTO_LINE_REACH = 150
# A spell card that would not cast is offered the run once more and no further:
# past that it is a card the game is refusing, not a tap it happened to swallow.
SPELL_ATTEMPTS = 2
# The 放棄 button, measured at x 12-205 and y 636-700 on the battle screen. It
# is the one piece of UI the playfield would otherwise reach over, and a drop
# pushed onto it is not a wasted troop but a button press: a hero pushed out
# three times landed at (49, 650), and the 結束戰鬥？ dialog it opened read as
# the battle being over, so every freeze and every hero ability was skipped and
# the report claimed the loot had never moved. That battle was winning at the
# time. Only this corner is excluded — trimming the whole bottom edge instead
# left the two lower flanks with no room to push past a village's boundary,
# which loses the army just as completely.
ABANDON_BUTTON = (215, 630)
# The scout screen's 下一個, measured at x 1328-1587 and y 581-700. The tactic
# goes in while the countdown still shows it, and a drop there pays the search
# fee and plays the rest of the tactic at an opponent nobody weighed.
NEXT_BUTTON = (1320, 575)
# The scout screen's 強化軍隊 and 強化英雄, x 228-745 and y 640-705 on the
# opening of run t1130k-d-a1: from x to x, and the height a drop over them is
# lifted to. They offer boosts, so a drop is kept off them like 下一個.
BOOST_BUTTONS = (225, 750, 635)
# Where a drop may go: the whole screen above the card row. The playfield's top
# (y 105) is the red-line search's range, not UI: a tile plan's line near the
# map's top corner runs above it.
DROP_FIELD = (0, 0, 1599, PLAYFIELD[3])
# The loot panel and our resource bars, the UI along the top, on the same
# opening: the panel reaches x 330 and y 250, the bars from x 1245 down to
# y 200. Each is the right or left edge and the height a drop under it is
# pushed down to; both corners lie off the map at the far zoom.
LOOT_PANEL = (330, 260)
STOCK_BARS = (1240, 210)
# A planned line has to run past the village, not merely start and end clear of
# it. `push_out` moves a point away from SCREEN_CENTRE, so a point near the
# centre has almost no direction to be pushed in and a line drawn straight
# across the village is refused at every probe, which loses the whole army.
# The four preset flanks all sit about 410 px out at their midpoint; this keeps
# a planned line in the same band and falls back to a flank when it is not.
MIN_LINE_RADIUS = 300

# The camera is measured rather than assumed, and only moved when it is really
# off; the tolerance leaves the drag for a camera genuinely left somewhere else.
# Known and open (#65): `village_box` barely follows the camera, so across ten
# recorded battles this never fired, and it would not catch a camera that was
# off either.
CAMERA_TOLERANCE = 60
CAMERA_ATTEMPTS = 2
# How short the village has to read before the pre-battle pinch to say the
# camera had drifted off the far zoom. Swept over a day of live rounds, every
# healthy one measured 500 to 572 px tall and the single round that deployed
# nothing measured 411 — a village grown too big for the screen and clipped at
# top and bottom. 470 sits between them with room on both sides. This is only
# ever reported, never acted on: the pinch has already happened.
#
# **It is the home village's number and it is only asked there.** The builder
# base is a smaller map, so at the same far zoom it reads shorter than this on
# every frame; see `_settle_zoom` for the sweep and for why a second constant
# would not work either.
ZOOM_CLIPPED = 470
# A camera drag starts from the middle of the screen, so neither end of it
# lands on the game's own button columns.
CAMERA_DRAG_MS = 350
CAMERA_SETTLE = 1.5

# How much clear ground a flank needs between the village's own red line and the
# edge of the playfield. The red-line fit it was set for sat 30 px outside the
# stroke and a refusal is answered by pushing 70 px further, so this is the line
# plus one push and nothing spare.
#
# It is why the camera has to move at all. The card row takes the bottom of the
# screen, which leaves the playfield 595 px tall, and a village fills nearly all
# of it: measured over nine battles the red line spans 530 to 575 of those. So a
# lower flank has under 30 px of ground to work with, which is how one recorded
# battle spent three pushes clamped against y 700 and another deployed nothing at
# all. Dragging the village up hands that side the room, at the cost of the side
# nobody is attacking.
FLANK_ROOM = 110

# How long the planner gets before the loop stops waiting and plays the fallback
# plan instead. The window it is measured against is the scout countdown,
# because the call starts at the top of one — measured on a recorded run, the
# opponent is read at 20:21:02 and the countdown ends at 20:21:31 — so a reply
# that arrives after it has already missed what it was for.
#
# **It bounds one attempt and not the call**, which is the thing to know before
# reading any number here as a deadline. `google-genai` allows three retries by
# default through tenacity, backing off about 1, 2 and 4 s, so the wall clock
# this permits is roughly four times itself and a timed-out call does not fail
# fast — it fails slowly and then plays the fallback plan. Measured with this at 30:
# one call returned successfully after 145.2 s, by which point the battle it was
# planning had been running unattended for nearly two minutes. It logged as an
# ordinary reply, which is why nobody noticed the guard had not held;
# `GeminiClient` says so out loud now.
#
# **The number is therefore a trade rather than a ceiling, and lowering it was
# measured and rejected.** Swept over 37 recorded planning calls, five ran past
# 20 s: 20.3, 20.5, 20.6, 21.2 and the 145.2. At 20 the first four stop
# returning a plan at all — they abort, retry to about 83 s, and play the fallback,
# which is a longer stall inside the same countdown than the 21 s answer they
# replace — while the one call that matters is still not caught. At 30 only the
# 145.2 misses, and it would miss 20 as well.
#
# So the way to close it is to bound the retries rather than the deadline, and
# that is a client-wide setting (`HttpOptions.retry_options`) shared with
# `_night_plan`. Nothing
# here measures how often a call fails transiently, which is what a retry buys,
# so that trade is not one this file can settle. The user chose to leave it as
# it is (#333); raise it again only with evidence that a late plan costs loot.
PLAN_TIMEOUT = 30

# How many frames in a row may show an opponent whose loot will not read before
# the loop stops waiting on it and asks for a different one. Measured over 72
# groups of consecutive scout frames across four batches: of the 70 that
# eventually read, not one took more than **2** consecutive misses to do it,
# while both of the two that never read ran to 17. This sits in that gap.
#
# Being wrong in the two directions does not cost the same. Waiting is what the
# loop used to do, and the scout countdown expires while it waits: measured live
# on one ten-round batch, two rounds stood on an unreadable panel until the game
# force-started the battle with the whole army still in its cards, and each then
# spent two more rounds standing down with 畫面不在主村 before the result screen
# could be cleared. About four and a half minutes and a search fee, twice, for a
# battle that ended 戰敗 at 0% with nothing deployed. Asking for another opponent
# costs 1400 gold.
UNREADABLE_SKIPS = 5
# **Opponents in a row whose loot will not read before the next one is attacked
# blind**, counted across the series rather than one search, since a reader that
# stays broken would otherwise skip every opponent and pay a search fee for each
# forever: on 2026-11-21 a game event repainted the panel and every series
# skipped eleven and played nothing. The user's rule (2026-11-21): the army is
# free, so play on and say loudly that the reader needs fixing. Five skips take
# about 65 s, well inside one search window. A row that reads resets it, and so
# does the battle it forces.
UNREADABLE_OPPONENTS = 5
# **Opponents in a row in one search that read under the thresholds before the
# next one is attacked anyway**, the user's rule too (2026-11-21): troops cost
# nothing while each skip costs a fee, so a league too poor for the thresholds
# should still be farmed. Reset by an unreadable opponent and by a new search.
POOR_SKIPS = 10
# How long the opponent just skipped is not believed again. The game answers
# 下一個 a moment late, and the next frame can still be that opponent: measured
# 2026-09-26, the frame after the tap was the same panel, same countdown, button
# and all, and the loop tapped 下一個 a second time; in another run the button had
# already gone, which read as an expired countdown and attacked the next opponent
# unseen, reporting the skipped one's loot. The next opponent read 2 to 3 seconds
# after the tap. Past this the reading counts again, since a tap that never
# landed leaves exactly that opponent on screen with its countdown running.
# **The panel going away is read as well, and not always the same**: over the
# run logs of 2026-11-17 to 11-30, 63 of 640 readings within a second of the tap
# differed from the one before it in a figure or two, mostly the small dark
# row (4896 against 4899, 93 against 9384), and were taken for a new opponent:
# twice on 2026-11-30 `dataset scout` kept the same village again and pressed
# 結束戰鬥 into the game's answer to 下一個, which lost the press (see
# `_same_opponent`). A figure can also be read short of its last digits, as
# the panel goes away or in the first reading of an opponent: over the attack
# run logs of 2026-11-17 to 12-29, 17 of 1,103 readings within 2 s of the tap
# matched the skipped opponent only by leading digits, none of them a new one,
# and on 12-29 such a battle was lost with nothing deployed.
NEXT_SETTLE = 3.0
# **How long 結束戰鬥 is given to bring the village back** before what is on
# screen instead is looked into, and how often it is pressed. A press can be
# lost, and the opponent that comes up next has a countdown of its own that
# ends in a battle with nothing deployed. An opponent still offering 下一個
# `NEXT_SETTLE` after a press gets another; anything else at the end of the
# wait is `uncovered`'s. Neither number is measured: the wait is a few
# times the 2 to 3 s the game takes to answer 下一個.
LEAVE_PATIENCE = 10.0
LEAVE_PRESSES = 3

# The scout countdown is 30 seconds; this polls a second at a time and leaves
# room for a slow frame rather than sitting through a whole battle.
COUNTDOWN_ATTEMPTS = 45
# Consecutive unreadable frames that end the wait early. One is a moment of
# animation over the panel; three in a row is a screen this cannot read.
UNREADABLE_ATTEMPTS = 3

BATTLE_TIMEOUT = 240
# Two things routinely cover the home village between runs: a building panel
# left open by a stray tap, which back closes, and the idle-disconnect dialog,
# which a loop that leaves the game sitting between rounds will certainly meet.
# That one is
# answered by its own 重新登入遊戲 button, with a restart only when the tap did not
# clear it; `ui.runner`'s `relogin` owns both.
# A battle that pays out a reward covers the village with it, and the card tears
# itself open over about fifteen seconds before its 繼續 button appears. Nothing
# can be read off those frames — measured over one payout, `battle_over`,
# `attack_menu_open`, `idle_disconnected` and `read_stock` all answer no on every
# one of them — and the 攻擊 tap lands on the popup instead of the corner. Three
# attempts ran out a beat before the button arrived, so the whole round stood
# down with 畫面不在主村 and waited a minute for the next one to walk the same
# path. Five covers the animation with room for the card that follows it.
#
# **Which of the two ways out that card takes is no longer certain, and both
# work.** It used to be `_leave_result`, because a reward dismisses from where
# 回營 sits and `battle_over` answered True for it under the old 0.15 by
# construction. Nothing here re-measured its 繼續 button against the 0.25 that
# replaced it, and there is no fixture of one to measure — so it either still
# reads as a result screen and leaves that way, or it reads as nothing and
# `uncovered` presses `back` at it like any other popup. Worth settling with one
# capture of a payout if a run is ever seen stuck on one.
HOME_ATTEMPTS = 5
HOME_RETRY_DELAY = 3
# How the loading screen is waited out. Nothing on it answers a tap, and the
# two outages measured ran 25 to 40 minutes with the game coming back on its
# own; restarting it, or the emulator, shortened neither. So the wait is long,
# and it is polled at a pace that keeps a whole outage to a few hundred
# captures taken straight off the emulator rather than through `_frame`, since
# a recorded run has nothing to learn from that many copies of the same bar.
SERVER_POLL = 10.0
SERVER_POLLS = 270
# The result screen animates its stars in before its button answers, so leaving
# it is a poll rather than a tap.
RESULT_ATTEMPTS = 4
RESULT_RETRY_DELAY = 3
# The stars land one at a time, so a count is taken once two looks this far
# apart agree on it, looking no more than this many times. Measured on a 100%
# battle shot every second: one star on the first frame of the result screen,
# two on the next and three on the one after, all within about two seconds.
STAR_POLL = 1.0
STAR_LOOKS = 12
# The army screen comes up before the search fee is charged, so an army too
# small to attack with backs out for free rather than paying for a battle it
# cannot fight.
#
# **Half rather than the 0.9 this started at, because training is instant.** The
# old line was drawn for an army still filling, where anything under it would be
# over it a few minutes later. What it catches now is a saved army that does not
# fill the camp, and the ordinary reason for that is a barracks upgrade nobody
# has re-armed yet — an army worth a little less than the camp allows, which
# fights perfectly well and is not worth standing a run down for. Under half is
# the other thing: measured 2026-09-22, a limited-time event ended and took its
# troops out of the saved army, leaving 20 of 340. That one never clears, which
# is why `commands.attack` ends the series on it rather than coming round again.
MIN_ARMY_RATIO = 0.5


def _too_small(strength: tuple[int, int]) -> bool:
    """Whether a reading of the army screen is too far under the camp to fight with."""
    return strength[0] < strength[1] * MIN_ARMY_RATIO


def _same_opponent(seen: LootOffer, leaving: LootOffer | None) -> bool:
    """Whether a reading taken inside `NEXT_SETTLE` can be the opponent 下一個 was pressed on.

    The gold or the elixir matching to the coin is enough: the panel fading
    out misreads a row or two, and two opponents in a row offering exactly the
    same gold or elixir is not a case to plan for. So is one figure being the
    leading digits of the other, at least four of them so that a stray `8`
    matches nothing: a panel still being drawn or already going away reads a
    figure short of its last digits, in either of the two readings. Taking a
    new opponent for the old one costs the rest of `NEXT_SETTLE`, after which
    it counts again.
    """
    if leaving is None:
        return False
    rows = ((seen.gold, leaving.gold), (seen.elixir, leaving.elixir))
    return seen == leaving or any(
        (one > 0 and one == other)
        or (min(one, other) >= 1000 and str(max(one, other)).startswith(str(min(one, other))))
        for one, other in rows
    )


def _waived(
    view: ScoutView | None, poor: int, thresholds: LootThresholds
) -> ThresholdWaiver | None:
    """Why this opponent is attacked without the thresholds, None where they decide it.

    None for a forced battle as well, which the countdown decided.
    """
    if view is None:
        return "unreadable"
    if poor < POOR_SKIPS or not view.can_skip or thresholds.accepts(view.loot):
        return None
    logger.warning(
        "%d opponents in a row read under the thresholds; attacking this one anyway. "
        "The thresholds may be too high for this league",
        poor,
    )
    return "poor"


def _matched(png: bytes) -> bool:
    """Whether the builder base's matchmaker has opened a battle on this frame.

    A card row with the matchmaker gone, and no village under it: the
    village's own buttons along the bottom read as a card row too.
    """
    return not searching_opponent(png) and current_world(png) is None and bool(card_groups(png))


def clear_of_controls(point: tuple[int, int]) -> tuple[int, int]:
    """Pull a drop onto the ground the UI leaves free.

    Two things are in the way. The card row takes the bottom of the screen, and
    a tap down there is not a drop at all — it selects a card. That is how a
    plan answering y_pct 80 sent a hero to y 720 and spent all five of its
    attempts tapping its own army bar, and neither the plan's own line nor a
    flank fitted to the village boundary was being held inside the playfield.

    The 放棄 button is the other, in the corner the lower-left flank pushes
    towards; a drop landing on it opens 結束戰鬥？, which then reads as the
    battle being over. That one is dodged by lifting rather than by moving
    aside: a point ends up there because it is heading away from the village,
    and shifting it right would send it back towards the boundary it is clearing.
    The scout screen's 下一個 in the other corner and its boost buttons are
    lifted clear the same way, and a drop under the loot panel or the resource
    bars along the top is pushed down off them. Nothing else limits a drop:
    the top of the screen is ground like any other.
    """
    left, top, right, bottom = DROP_FIELD
    x = min(max(point[0], left), right)
    y = min(max(point[1], top), bottom)
    if x < ABANDON_BUTTON[0]:
        y = min(y, ABANDON_BUTTON[1])
    elif x > NEXT_BUTTON[0]:
        y = min(y, NEXT_BUTTON[1])
    elif BOOST_BUTTONS[0] <= x <= BOOST_BUTTONS[1]:
        y = min(y, BOOST_BUTTONS[2])
    if x < LOOT_PANEL[0]:
        y = max(y, LOOT_PANEL[1])
    elif x > STOCK_BARS[0]:
        y = max(y, STOCK_BARS[1])
    return (x, y)


def deploy_line(count: int, *anchors: tuple[int, int]) -> list[tuple[int, int]]:
    """Evenly spaced positions along a flank, walking through every anchor given.

    Two anchors is a straight chord; three or more bend it, which is what a flank
    fitted to a village's own boundary needs, since a chord across a diamond cuts
    back inside it. Every point is cleared of the button, not only the anchors:
    the span between two of them can cross that corner while both sit clear of it.
    """
    marks = list(anchors) or [DEPLOY_START, DEPLOY_END]
    if len(marks) == 1:
        marks = marks * 2
    legs = len(marks) - 1
    step = max(count - 1, 1)
    points: list[tuple[int, int]] = []
    for i in range(count):
        # Which leg this point falls on, and how far along that leg it sits.
        travelled = i / step * legs
        leg = min(int(travelled), legs - 1)
        (x0, y0), (x1, y1) = marks[leg], marks[leg + 1]
        offset = travelled - leg
        points.append(
            clear_of_controls((round(x0 + (x1 - x0) * offset), round(y0 + (y1 - y0) * offset)))
        )
    return points


def push_out(
    point: tuple[int, int], steps: int, centre: tuple[int, int] = SCREEN_CENTRE
) -> tuple[int, int]:
    """Move a drop further from the village, kept on the map, the screen and off the UI.

    The map is a diamond, so clamping to the playfield rectangle alone pushed
    drops into corners that are not on the map at all: a hero refused four times
    ended up at (30, 175), where the map only spans x 596 to 1004, and the game
    had nothing to accept. `DEPLOY_BOUND.clamp` is what keeps a push heading
    outwards from leaving the board.

    `centre` is where the village is sitting, which is the screen middle until
    the camera is dragged to free up a flank hidden behind the card row.
    """
    dx, dy = point[0] - centre[0], point[1] - centre[1]
    span = max((dx * dx + dy * dy) ** 0.5, 1.0)
    return clear_of_controls(
        DEPLOY_BOUND.model_copy(update={"centre": centre}).clamp((
            round(point[0] + dx / span * PUSH_STEP * steps),
            round(point[1] + dy / span * PUSH_STEP * steps),
        ))
    )


def push_line(
    anchors: tuple[tuple[int, int], ...], steps: int, centre: tuple[int, int] = SCREEN_CENTRE
) -> list[tuple[int, int]]:
    """Every anchor of a flank moved the same distance further from the village."""
    return [push_out(anchor, steps, centre) for anchor in anchors]


# The acts that cast a spell. Only freeze cards are told apart on the row
# (`freeze_cards`); every other spell card is one bucket, which `rage` and
# `haste` both cast from, so a plan names what it means to cast while an army
# carrying both would have either step take the first such card.
SPELL_ACTS = ("rage", "haste", "freeze")


def cast_from(act: str) -> str:
    """The act whose cards a step takes: `haste` shares `rage`'s bucket, every other act is its own."""
    return "rage" if act == "haste" else act


def merged(steps: list[AttackStep]) -> list[AttackStep]:
    """Neighbouring spell steps of one kind, folded into the single cast they mean.

    The prompt asks for one step carrying every bottle's point and the planner
    does not comply: measured on its first live reply it wrote `rage → rage →
    rage → rage`, one step per bottle. That is not free the way a list is.
    Every step selects the card again and reads it back afterwards, about 3.4 s
    apiece, so those four spread from 11 s to 21 s into the battle — and a rage
    lasts 18, meaning the first had nearly expired before the last went down.

    Only *neighbours* are folded, because two casts with a `wait` between them
    are a tactic asking for exactly that: rage now, rage again when the push
    reaches the next ring. It is the ones with nothing in between that cannot
    have meant to be spread out, since nothing separates them but the loop's own
    cost.
    """
    out: list[AttackStep] = []
    for step in steps:
        if out and step.act == out[-1].act and step.act in SPELL_ACTS:
            out[-1] = out[-1].model_copy(update={"at": [*out[-1].at, *step.at]})
            continue
        out.append(step)
    return out


def _reads(step: AttackStep) -> str:
    """One step as a few words, for the line the log prints a whole tactic on."""
    if step.act == "wait":
        return f"wait {step.seconds}s"
    who = f" {step.who}" if step.act in ("hero", "ability") and step.who != "unknown" else ""
    where = f" x{len(step.at)}" if len(step.at) > 1 else ""
    return f"{step.act}{who}{where}"


def planned_line(
    plan: AttackPlan | NightPlan | None,
) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """The line a plan drew on screen, or None when it is not one the loop can work with.

    A line named by tile has no place on screen until a battle's lattice gives
    it one (`_flank`), so here it is None and the plan's named flank stands in.
    A line whose midpoint sits on the village is the failure case: every probe
    along it is refused and `push_out` has no room to move it, so the caller
    needs to know to use a named flank instead rather than lose the army.
    """
    if (
        plan is None
        or not isinstance(plan.deploy_start, ScreenPoint)
        or not isinstance(plan.deploy_end, ScreenPoint)
    ):
        return None
    start, end = plan.deploy_start.pixels(), plan.deploy_end.pixels()
    dx = (start[0] + end[0]) / 2 - SCREEN_CENTRE[0]
    dy = (start[1] + end[1]) / 2 - SCREEN_CENTRE[1]
    radius = (dx * dx + dy * dy) ** 0.5
    if radius < MIN_LINE_RADIUS:
        logger.info(
            "The planned line runs %.0f px from the middle, so it crosses the village; "
            "falling back to the %s flank",
            radius,
            plan.deploy_from,
        )
        return None
    return start, end


def deploy_candidates(
    plan: AttackPlan | NightPlan | None,
) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """The lines in order of preference: what the plan drew, its flank, then the rest.

    `_flank` plays the first and nothing tries the others: a flank the village
    has grown over is answered by the troop passes pushing the line out
    (`_spread_troops`, and `_spread_night` on the builder base), not by
    switching sides.
    """
    sides = sorted(DEPLOY_LINES, key=lambda side: side != (plan.deploy_from if plan else ""))
    line = planned_line(plan)
    return ([line] if line else []) + [DEPLOY_LINES[side] for side in sides]


# The furthest out a troop line laid by tile goes: half a tile in from the map's
# edge, so a line pushed out, or one beside refused ground on the edge's own
# next line, still lies on the map rather than on its border.
EDGE_INSET = 0.5
# How finely a tile line is walked when it is cut to the part of it clear of the UI.
TILE_SAMPLE = 0.25


def plan_point(
    point: ScreenPoint | TilePoint, panned: tuple[int, int], lattice: Lattice | None
) -> tuple[int, int]:
    """Where one of a plan's points is on screen now: a screen point carried by the camera's drag, a tile off the battle's lattice.

    A tile is read off the frame the camera already stands on, so the drag is in it.
    """
    if isinstance(point, TilePoint):
        if lattice is None:
            raise ValueError("a tile needs the battle's lattice")
        x, y = lattice.at(point.i, point.j)
        return round(x), round(y)
    x, y = point.pixels()
    return x + panned[0], y + panned[1]


def screen_span(line: tuple[tuple[int, int], ...], lattice: Lattice) -> TileSpan:
    """The stretch of the map's edge a line drawn on screen runs beside: the edge nearest its middle, between its two ends."""
    ends = [lattice.tile_of(*point) for point in (line[0], line[-1])]
    i = (ends[0][0] + ends[1][0]) / 2
    j = (ends[0][1] + ends[1][1]) / 2
    tiles = lattice.tiles
    gaps: dict[MapSide, float] = {"A": j, "B": tiles - i, "C": i, "D": tiles - j}
    side = min(gaps, key=gaps.__getitem__)
    along = [min(max(end[0] if side in "AD" else end[1], 0), tiles) for end in ends]
    return TileSpan(side=side, start=round(along[0], 2), end=round(along[1], 2))


def tile_line(tiles: TileFlank, pushed: int = 0) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """The two ends of a tile plan's troop line, `pushed` tiles further out, cut to its longest stretch clear of the UI.

    Cut rather than clamped: a point moved off the UI moves towards the
    village. None where no two points of the stretch are clear.
    """
    depth = max(tiles.depth - pushed, EDGE_INSET)
    start, end = tiles.span.start, tiles.span.end
    count = max(round(abs(end - start) / TILE_SAMPLE), 1)
    points = [
        (round(x), round(y))
        for x, y in (tiles.at(depth, start + (end - start) * k / count) for k in range(count + 1))
    ]
    best: list[tuple[int, int]] = []
    run: list[tuple[int, int]] = []
    for point in points:
        run = [*run, point] if clear_of_controls(point) == point else []
        if len(run) > len(best):
            best = run
    return (best[0], best[-1]) if len(best) >= 2 else None


def troop_tiles(no_deploy: np.ndarray, lattice: Lattice, span: TileSpan) -> TileFlank | None:
    """The troop line on this battle: straight along a stretch of the map's edge, one line outside the ground the game refuses there.

    The outermost refused ground on the stretch is the field model's
    (`parsers.ground.refused_depth`); the troops go on the whole line outside
    it, never past `EDGE_INSET` from the map's edge. None where no refused
    ground reads on the stretch or the stretch lies under the UI, and the
    plan's preset flank stands in.
    """
    refused = refused_depth(no_deploy, lattice, span)
    if refused is None:
        logger.warning(
            "No refused ground reads along side %s from %s to %s; the troops take the preset flank",
            span.side, span.start, span.end,
        )  # fmt: skip
        return None
    depth = max(round(refused) - 1, EDGE_INSET)
    tiles = TileFlank(lattice=lattice, span=span, refused=refused, depth=depth)
    if (ends := tile_line(tiles)) is None:
        logger.warning(
            "Side %s from %s to %s lies under the UI; the troops take the preset flank",
            span.side, span.start, span.end,
        )  # fmt: skip
        return None
    logger.info(
        "Troops along side %s from %s to %s: the refused ground starts %s tile(s) in from the "
        "edge, the line goes %s in, at %s to %s",
        span.side, span.start, span.end, refused, tiles.depth, *ends,
    )  # fmt: skip
    return tiles


def single_spots(
    line: list[tuple[int, int]], centre: tuple[int, int] = SCREEN_CENTRE
) -> list[tuple[int, int]]:
    """Where to try a one-off drop, best first: the middle of the line, then out, then along.

    `push_out` stops moving a point once it reaches the edge of `DEPLOY_BOUND`,
    because everything past that is clamped back onto the same place. Measured
    live, a siege machine refused at (266, 199) was pushed four more times and
    came back to within two pixels of itself every time, so it spent nine seconds
    finding out what the first attempt had already said and the unit was lost.

    Whatever the pushes cannot reach is tried along the line instead, which is
    ground the troops are about to be spread over anyway.
    """
    middle = len(line) // 2
    spots: list[tuple[int, int]] = []
    for spot in (
        *(push_out(line[middle], step, centre) for step in range(DEPLOY_ATTEMPTS)),
        *(line[(middle + offset) % len(line)] for offset in (2, -2, 4, -4)),
    ):
        if all(((spot[0] - x) ** 2 + (spot[1] - y) ** 2) ** 0.5 >= SPOT_APART for x, y in spots):
            spots.append(spot)
    return spots[:DEPLOY_ATTEMPTS]


def onto_line(
    spot: tuple[int, int], line: list[tuple[int, int]], centre: tuple[int, int]
) -> tuple[int, int]:
    """A one-off drop moved out onto the troops' line when the planner aimed it inside.

    The planner places the siege machine and the heroes along the line it drew,
    which is the prompt's base line copied; the troops go down along the line
    `_flank` lays outside the village's refused ground, which on a large
    village sits well outside it. Over eleven recorded rounds 23 of those spots were
    refused, the siege machine's on five rounds; 21 of them sat square across
    from the troops' line, 13 to 108 px inside it, and the other two just past
    its end. A refused card is retried from the shared ladder,
    so they all went to the line's middle together three to four seconds
    later: the siege machine meant to lead the troops arrived behind them, and
    heroes meant for the two ends piled up in the middle.

    Only a spot square across from the line is moved. One past either end is
    left alone: that is where the prompt puts the heroes that clear the outside,
    and the line's own extension says nothing about the village there.

    This is settled here rather than asked of the planner, for the reason
    `spaced` gives: it never sees the line `_flank` fits, and cannot measure the
    pixels between a point it drew and one it did not.
    """
    legs = list(itertools.pairwise(line))
    index = min(range(len(legs)), key=lambda i: _gap(spot, *legs[i]))
    a, b = legs[index]
    share = _share(spot, a, b)
    # Only the line's own two ends can be passed. A spot facing a bend between
    # two legs projects just off the end of both, and is still square across.
    past_end = (index == 0 and share < 0) or (index == len(legs) - 1 and share > 1)
    share = min(max(share, 0.0), 1.0)
    foot = (a[0] + (b[0] - a[0]) * share, a[1] + (b[1] - a[1]) * share)
    # Measured across the leg rather than as distance from the centre: the map
    # is a diamond, so along an edge the radius changes as fast as the gaps
    # being told apart, and a spot past either end of the line — where the
    # prompt puts the heroes that clear the outside — reads as inside by it.
    inside = _side(spot, a, b) * _side(centre, a, b) > 0
    gap = math.dist(spot, foot)
    if not past_end and inside and ONTO_LINE_SLACK <= gap <= ONTO_LINE_REACH:
        return round(foot[0]), round(foot[1])
    return spot


def _share(spot: tuple[int, int], a: tuple[int, int], b: tuple[int, int]) -> float:
    """How far along from `a` to `b` the spot sits, square across, as a share of the way."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    return ((spot[0] - a[0]) * dx + (spot[1] - a[1]) * dy) / max(dx * dx + dy * dy, 1)


def _side(spot: tuple[int, int], a: tuple[int, int], b: tuple[int, int]) -> int:
    """Which side of the line through `a` and `b` the spot is on, by sign."""
    return (b[0] - a[0]) * (spot[1] - a[1]) - (b[1] - a[1]) * (spot[0] - a[0])


def _gap(spot: tuple[int, int], a: tuple[int, int], b: tuple[int, int]) -> float:
    """How far the spot is from the stretch of line between `a` and `b`."""
    share = min(max(_share(spot, a, b), 0.0), 1.0)
    return math.dist(spot, (a[0] + (b[0] - a[0]) * share, a[1] + (b[1] - a[1]) * share))


def spaced(points: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """The points, each moved off whatever bottle is already standing on it.

    `prompts/attack_plan.md` gives the planner the footprint and tells it two
    rages must not overlap, and the planner does not comply. The board is
    isometric, which is what makes the spacing impossible to eyeball: on one
    five-point reply four of the ten pairs sat inside one another, the closest
    being (768, 495) against (800, 378) — 121 px apart, clear of the ellipse's
    240 px axis and just inside its 120 px one. That is not a wording problem,
    since a model reading a screenshot cannot measure the distance between two
    points it has itself just invented, so the geometry is settled here instead
    of asked for.

    **It is settled by moving the point, not by dropping it.** Dropping was the
    first answer, and the caller made the loss back up from a fixed grid laid
    across the whole village. Measured over 24 live rounds the planner drew
    its 2x2 at 13% by 10% of the screen where the prompt asks for 15% by 13%,
    which puts the horizontal neighbour at 0.75 of a footprint and the vertical
    one at 0.56: the block collapsed to its own diagonal on **24 rounds out of
    24**, losing 48 of the 96 points asked for, and the grid filled the gap with
    bottles at (1000, 300) behind a village being attacked from the top left.
    An overlapping bottle wastes itself; one on the far side of the map wastes
    itself *and* leaves the ground the planner chose uncovered. Pushed out to
    the edge of the footprint it is standing on, that same tight block opens
    into the one the prompt asked for, over the ground the planner picked.
    """
    kept: list[tuple[int, int]] = []
    for point in points:
        clear = _clear_of(point, kept)
        if clear is not None:
            kept.append(clear)
    return kept


def _clear_of(point: tuple[int, int], kept: list[tuple[int, int]]) -> tuple[int, int] | None:
    """`point` moved out of every footprint already placed, or None if it will not go.

    The push is measured in footprints rather than pixels, where the ellipse is
    the unit circle and "clear" is simply a distance of 1, so leaving one is a
    single step along the line away from it. It repeats because a step can walk
    into the next bottle along, and because `clear_of_controls` can put the point
    straight back where it came from — a bottle pushed towards the card row has
    nowhere to go, and that is the case which runs out of attempts and is dropped
    after all, exactly as every crowded point used to be.

    `NUDGE_REACH` is what stops those repeats compounding into a walk across the
    village, which is the same wasted bottle this was written to prevent.
    """
    # The walk is measured from here rather than from `point`, because pulling a
    # point onto the playfield is not something this did to it: a plan point the
    # camera pan has carried under the card row arrives already 110 px out, and
    # charging that to the budget would drop it for a push it never took — while
    # the same clamped point with no neighbour beside it is returned unchecked.
    # Identical displacement, opposite verdicts, decided by whether a clash
    # happened to be nearby.
    spot = start = clear_of_controls(point)
    for _ in range(NUDGE_ATTEMPTS):
        clash = next(
            (
                (px, py)
                for px, py in kept
                if ((spot[0] - px) / RAGE_SPAN[0]) ** 2 + ((spot[1] - py) / RAGE_SPAN[1]) ** 2 < 1
            ),
            None,
        )
        if clash is None:
            return spot
        reach = (
            ((spot[0] - clash[0]) / RAGE_SPAN[0]) ** 2 + ((spot[1] - clash[1]) / RAGE_SPAN[1]) ** 2
        ) ** 0.5
        # Exactly on top of one already placed: there is no direction to push in,
        # and picking one would be inventing ground the planner never named.
        if not reach:
            return None
        step = NUDGE_CLEARANCE / reach
        spot = clear_of_controls((
            round(clash[0] + (spot[0] - clash[0]) * step),
            round(clash[1] + (spot[1] - clash[1]) * step),
        ))
        gone = (
            ((spot[0] - start[0]) / RAGE_SPAN[0]) ** 2 + ((spot[1] - start[1]) / RAGE_SPAN[1]) ** 2
        ) ** 0.5
        if gone > NUDGE_REACH:
            return None
    return None


def drop_points(
    line: list[tuple[int, int]], seed: int, taps: int = DROPS_PER_PASS
) -> list[tuple[int, int]]:
    """One card's worth of drops, spread over the whole line rather than bunched.

    `seed` rotates the starting point per card and per pass, so a card holding
    a single troop does not put it on the same spot every other card started on.

    `taps` is what the card actually holds where its corner can be read, and the
    full pass where it cannot; see `_spread_troops`.

    A pass covers the whole line either way; what `DROP_STRIDE` decides is the
    order, and the order is what a card holding fewer troops than the pass has
    taps gets judged on — it runs out partway through, so the ones it did put
    down are wherever the first few taps went.

    **A pass is longer than the line, so its later circuits land between the
    points of the first rather than back on them.** The stride cannot help with
    that: it decides the order within a circuit, and circuit two walks the same
    twelve points in the same order as circuit one. Without the offset a card of
    sixteen would stack its last four on the exact pixels its first four went
    to — which is what the stride exists to prevent, applied to a card big
    enough to come round again.
    """
    spots: list[tuple[int, int]] = []
    for i in range(taps):
        at = (seed + i * DROP_STRIDE) % len(line)
        x, y = line[at]
        # How far between this point and its neighbour, by which circuit this
        # is: the second lands halfway along, a third a third of the way.
        #
        # The neighbour is the previous point at the far end, because the line
        # is a segment and not a ring: wrapping to `line[0]` there aims the
        # offset at the other end of the flank, which put one drop 229 px away
        # from the point it was meant to sit beside — five gaps, and outside the
        # boundary the line was fitted to.
        laps = i // len(line)
        if laps:
            nx, ny = line[at + 1] if at + 1 < len(line) else line[at - 1]
            x += round((nx - x) / (laps + 1))
            y += round((ny - y) / (laps + 1))
        spots.append((x, y))
    return spots


def night_drops(
    lanes: list[list[tuple[int, int]]], seed: int, taps: int = DROPS_PER_PASS
) -> list[tuple[int, int]]:
    """One card's worth of drops, walking across the lanes as well as along them.

    The home village pours a card down one line, and on the builder base that
    line is the whole army: measured on a recorded round, six troop cards
    emptied onto twelve points of one 458 px flank, which puts the whole army in
    a single file about two troops to a point. Every piece of splash the base
    has — the multi mortar, the air bomb, the roaster — is then one shot for
    several troops.

    Consecutive taps change lane as well as position, so a card that runs dry
    partway through has still spread over the band rather than filled the lane
    it started on — the same reason `DROP_STRIDE` orders a circuit the way it
    does, applied to the other axis.
    """
    spread = [drop_points(lane, seed, taps) for lane in lanes]
    return [spread[tap % len(spread)][tap] for tap in range(taps)]


def planned_drops(
    plan: AttackPlan | NightPlan, frame: bytes, panned: tuple[int, int] = (0, 0)
) -> PlannedTactic:
    """Where a plan's taps would go on one frame, for a picture rather than a battle.

    `frame` is the battle as the camera stood for the first drop and `panned`
    what `_pan` had recorded by then. On that pair this is what the runner
    plays: `_flank`'s fit read off the frame, `_act`'s spots, `_cast`'s bottles
    counted off the frame's own card row, the builder base's lanes. The tests
    play the runner itself against it on the reference frames, since it repeats
    how the runner strings those together rather than sharing it.

    What it cannot say is what the game then does with a tap: a refused drop is
    sent again somewhere else, a pass that lands nothing pushes the flank out,
    and every step is played later than the plan's own clock by what the steps
    before it took.
    """
    centre = (SCREEN_CENTRE[0] + panned[0], SCREEN_CENTRE[1] + panned[1])
    screen = plans.on_screen(plan) if isinstance(plan, AttackPlan) else plan
    preset = deploy_candidates(screen)[0]
    anchors = flank = _shifted(preset, panned)
    lattice: Lattice | None = None
    gap: LatticeGap | None = None
    tiles: TileFlank | None = None
    field = read_field(frame, "day" if isinstance(plan, AttackPlan) else "night")
    if isinstance(field, str):
        gap, plan = field, screen
    else:
        lattice, no_deploy = field
        tiles = troop_tiles(no_deploy, lattice, plan.tile_span or screen_span(flank, lattice))
        if tiles is not None:
            anchors = tile_line(tiles) or flank
    line = (
        deploy_line(LINE_POINTS, *anchors)
        if tiles is not None
        else deploy_line(LINE_POINTS, *push_line(anchors, 0, centre))
    )
    box = village_box(frame)
    below = sum(y for _, y in preset) / len(preset) > SCREEN_CENTRE[1]
    if isinstance(plan, NightPlan):
        lanes = (
            [line]
            if tiles is not None
            else [
                deploy_line(LINE_POINTS, *push_line(anchors, lane, centre))
                for lane in range(NIGHT_LANES)
            ]
        )
        row, steps = _night_steps(plan, frame, lanes, panned, lattice)
    else:
        row, steps = _day_steps(plan, frame, line, panned, lattice)
    return PlannedTactic(
        row=row,
        lattice=lattice,
        lattice_gap=gap,
        tiles=tiles,
        # `_clear_flank`'s own arithmetic, which a camera already dragged has had.
        drag=None
        if box is None or panned != (0, 0)
        else min(0, PLAYFIELD[3] - box[3] - FLANK_ROOM)
        if below
        else max(0, PLAYFIELD[1] - box[1] + FLANK_ROOM),
        steps=steps,
    )


def _shifted(
    points: Iterable[tuple[int, int]], panned: tuple[int, int]
) -> tuple[tuple[int, int], ...]:
    """Points drawn for a centred village, where a camera dragged by `panned` shows them."""
    return tuple((x + panned[0], y + panned[1]) for x, y in points)


def day_cards(frame: bytes, groups: list[list[int]]) -> tuple[list[int], list[int], list[int]]:
    """The home village row's troop, spell and one-off cards, read as `_deploy` reads them.

    The first group is the troops; after it a counted card is a spell and the
    rest are the siege machine and the heroes. **A counted card ahead of every
    one-off card is a troop too**: the game puts the level-1 card with a crate
    beside its count right after the troops, 26 px on, so it reads as a group of
    its own. Taken for a spell, its troops went down at the rage points nine
    seconds in and the card never emptied (2026-11-26). With no one-off card at
    all the spells follow the troops as well, so nothing counted is moved.
    """
    rest = [x for group in groups[1:] for x in group]
    counted = counted_cards(frame, rest)
    singles = [x for x in rest if x not in counted]
    ahead = [x for x in counted if singles and x < singles[0]]
    troops = (groups[0] if groups else []) + ahead
    return troops, [x for x in counted if x not in ahead], singles


def _day_steps(
    plan: AttackPlan,
    frame: bytes,
    line: list[tuple[int, int]],
    panned: tuple[int, int],
    lattice: Lattice | None = None,
) -> tuple[CardRow | None, list[PlannedDrop]]:
    """A home village plan's steps as `_play_tactic` would place them, and the row they were read for.

    The row is classified as `_deploy` classifies it (`day_cards`), and of the
    one-off cards the first is the siege machine when the plan sends one and
    the others heroes, sent left to right whatever hero a step names.
    """
    centre = (SCREEN_CENTRE[0] + panned[0], SCREEN_CENTRE[1] + panned[1])
    middle = line[len(line) // 2]
    groups = card_groups(frame)
    troops, spells, singles = day_cards(frame, groups)
    freezes = freeze_cards(frame, spells)
    cards = {"freeze": list(freezes), "rage": [x for x in spells if x not in freezes]}
    held = {x: card_count(frame, x) for x in spells}
    machine = singles[:1] if plan.acts("siege") else []
    unsent = singles[len(machine) :]
    row = (
        CardRow(
            troops=[card_count(frame, x) for x in troops],
            singles=len(singles),
            rages=[held[x] for x in cards["rage"]],
            freezes=[held[x] for x in cards["freeze"]],
        )
        if groups
        else None
    )
    steps = merged(plan.steps)
    left = Counter(cast_from(step.act) for step in steps)
    spent: dict[int, int] = {}
    clock = 0
    drops: list[PlannedDrop] = []
    for step in steps:
        if step.act == "wait":
            clock += step.seconds
            continue
        points = tuple(plan_point(point, panned, lattice) for point in step.at)
        drop = PlannedDrop(act=step.act, who=step.who, seconds=clock)
        if step.act in ("siege", "hero"):
            drop.at = [clear_of_controls(onto_line(points[0], line, centre) if points else middle)]
            # `unknown` is every hero still in hand, a named one the next card along.
            sent = (
                machine if step.act == "siege" else unsent[: None if step.who == "unknown" else 1]
            )
            drop.cards = len(sent)
            if step.act == "hero":
                del unsent[: len(sent)]
        elif step.act == "troops":
            drop.lines = [line]
            drop.cards = len(troops)
        elif step.act in SPELL_ACTS:
            own = cards[cast_from(step.act)]
            unread = 1 if step.act == "freeze" else RAGE_BOTTLES
            wanted = max(sum(held[x] or unread for x in own), 1)
            targets = tuple(spaced(list(points))) or (middle,)
            # A frame with no card row says nothing about the bottles, so no
            # point of the plan is drawn as cast; a row with no such card casts nothing.
            # The runner casts over as many points as the row has bottles; the
            # plan's points past that count are as bare as the ones inside it.
            if groups:
                last = left[cast_from(step.act)] == 1
                drop.at = _bottles(own, held, spent, targets[:wanted], last=last)
            drop.unused = [spot for spot in targets if spot not in drop.at]
            drop.cards = len(own)
        if row is None:
            drop.cards = None
        left[cast_from(step.act)] -= 1
        drops.append(drop)
    return row, drops


def _bottles(
    cards: list[int],
    held: dict[int, int | None],
    spent: dict[int, int],
    targets: tuple[tuple[int, int], ...],
    *,
    last: bool,
) -> list[tuple[int, int]]:
    """Where each bottle of one spell step lands: `_cast_some` before the last step of its act, `_cast` on it.

    `held` is each card's count off the opening frame and `spent` what earlier
    steps took, which this adds to. A card whose count will not read is taken
    to hold a bottle for every tap, as the runner takes it.
    """

    def remaining(x: int) -> int:
        return max((held[x] or 0) - spent.get(x, 0), 0)

    landed: list[tuple[int, int]] = []
    if last:
        pending = [x for x in cards if not held[x] or remaining(x)]
        start = 0
        for x in pending:
            landed += [
                targets[(start + i) % len(targets)] for i in range(remaining(x) or len(targets))
            ]
            start += remaining(x)
        return landed
    cells = list(targets)
    for x in cards:
        taps = min(remaining(x) if held[x] else len(cells), len(cells))
        landed += cells[:taps]
        spent[x] = spent.get(x, 0) + taps
        del cells[:taps]
    return landed


def _night_steps(
    plan: NightPlan,
    frame: bytes,
    lanes: list[list[tuple[int, int]]],
    panned: tuple[int, int],
    lattice: Lattice | None,
) -> tuple[CardRow | None, list[PlannedDrop]]:
    """A builder base plan as `_deploy_night` would place a first stage: the machine, then `lanes`, the troop line or the preset flank's band."""
    centre = (SCREEN_CENTRE[0] + panned[0], SCREEN_CENTRE[1] + panned[1])
    slots = [slot for group in card_groups(frame) for slot in group]
    troops = counted_cards(frame, slots, NIGHT_COUNT_WHITE_RATIO)
    machines = live_cards(frame, [slot for slot in slots if slot not in troops])
    shared = single_spots(lanes[0], centre)[0]
    aimed = [
        push_out(plan_point(point, panned, lattice), 0, centre)
        if isinstance(point, ScreenPoint) or lattice is not None
        else shared
        for point in plan.hero_points
    ]
    return (
        CardRow(troops=[card_count(frame, x) for x in troops], singles=len(machines))
        if slots
        else None
    ), [
        PlannedDrop(
            act="machine",
            seconds=0,
            # A row with no machine on it still gets the spot one would go to.
            at=[*aimed, *[shared] * (max(len(machines), 1) - len(aimed))][: max(len(machines), 1)],
            cards=len(machines) if slots else None,
        ),
        PlannedDrop(
            act="troops",
            seconds=plan.troops_after,
            lines=lanes,
            cards=len(troops) if slots else None,
        ),
    ]


# The frame every battle keeps before its first drop, and the line that says so
# with the camera's shift, which `commands.OPENING` reads back for `ai_coc draw`.
OPENING_FRAME = "opening"
OPENING_LINE = "The first drop follows %s.png, the camera %s off where the battle opened"

# External dataset screen-capture sidecar and upper bound on filename probing.
WORLDS_TSV = "worlds.tsv"
SCREEN_SEQ_ATTEMPTS = 10_000


def _existing_world_stems(worlds_path: Path) -> set[str]:
    """Read stems already recorded in `worlds.tsv` so new frames never reuse one."""
    if not worlds_path.exists():
        return set()
    stems: set[str] = set()
    with worlds_path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            stem = line.strip().partition("\t")[0]
            if stem:
                stems.add(stem)
    return stems


def _append_world_entry(worlds_path: Path, stem: str, world: World) -> None:
    r"""Append one headerless UTF-8 LF `<stem>\\t<day|night>\\n` line to `worlds.tsv`."""
    leading = ""
    if worlds_path.exists():
        with worlds_path.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            if size > 0:
                handle.seek(size - 1)
                if handle.read(1) != b"\n":
                    leading = "\n"
    with worlds_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{leading}{stem}\t{world}\n")


PLAN_PROMPT = PROMPTS["attack_plan"]
# The builder base gets its own, because most of the home village's prompt is
# about things that do not exist there: spells, their two clocks, and each
# hero's own ability moment. What is left is the drop line and where the
# machine goes, and a prompt that spends four paragraphs on absent mechanics is
# a prompt that invites answers about them.
NIGHT_PROMPT = PROMPTS["night_plan"]


class GameLeftError(RuntimeError):
    """The game no longer held its display, so the round taps nothing more."""


class BattleGoneError(RuntimeError):
    """A home village battle frame drew no 放棄 plate, so the tactic stops tapping."""


# The outcome a round reports when it stands down on one of these.
STOOD_DOWN: dict[type[RuntimeError], AttackOutcome] = {
    SessionTakenError: "session_taken",
    GameLeftError: "game_left",
}


class AttackRunner(ScreenRunner):
    """Drives one attack from the home village and back.

    Screen reading never involves Gemini; only the tactical choice does, and only
    once an opponent has already passed the loot thresholds, so a skipped
    opponent costs nothing. Without `ai`, or if the call fails, the fixed flank
    and spell grid are used instead.

    **A `ScreenRunner` rather than a `GameRunner`**, which is where the screen,
    the tap and the recorded capture come from. It is not the other one because
    it cannot use `_home`: that method means the home village and answers a
    covered screen with `back`, where this loop has a result screen to leave, a
    matchmaker to sit through and a loading screen to wait out — see
    `_open_attack_menu`, which is its own answer to the same question.

    `should_stop` is checked between opponents only. A battle already under way
    is played out: abandoning one mid-deploy would leave the army on the field
    and the game on a screen the next run does not know how to get home from.
    """

    # Which village to play. The two are different games under one loop: the
    # home village scouts opponents, weighs their loot against thresholds and
    # pays a search fee, while the builder base is matched against a live player
    # with nothing to skip and nothing to weigh. What they share is everything
    # after the battle opens — the boundary, the drop line, the probing, the
    # card row — which is why this is a field rather than a second runner.
    #
    # **None plays whichever village the game is on**, read the first time a
    # round finds one; nothing here sails, since crossing is `ai_coc world --day` / `--night`.
    # Once read or named it holds for the series, and a round that finds the
    # other village ends the series rather than crossing to this one.
    world: World | None = "day"
    thresholds: LootThresholds
    # How full every storage has to be before the run stands itself down, as a
    # share of what that storage holds; 0 never stands one down. One number for
    # both villages, because the ceilings themselves are read off the game.
    stop_at: int = 0
    # Which counters on this village stand the run down too once one shows an
    # idle slot; see `_stood_down`.
    until_idle: list[IdleRole] = Field(default_factory=list)
    max_skips: int = 20
    # Who to ask the one question the parsers cannot answer: how to attack. None
    # is an ordinary answer, and the loop plays its village's fallback plan.
    ai: GeminiClient | None = None
    # A plan settled before the run, which skips the Gemini call entirely. This is
    # what `--plan` fills, and it is how a hand-written tactic is replayed
    # exactly: the loop plays what it is given rather than asking for its own.
    # Each village plays only its own kind; `commands.attack` pairs them.
    plan: AttackPlan | NightPlan | None = None
    # What each village plays when the series was handed no plan and reads its
    # village from the game: the settings file's `plans`, None asking `ai`.
    settled: dict[World, AttackPlan | NightPlan | None] = Field(default_factory=dict)
    # What a village plays where `ai` is not asked, cannot answer or fails: its
    # configured plan, or the shipped default of one configured for `ai`.
    fallbacks: dict[World, AttackPlan | NightPlan] = Field(default_factory=dict)
    # The daily stars' next reset, the journal's or the one this run read. While
    # it is ahead nothing reads it again: once a day is enough (the user, 2026-12-27).
    stars_reset: datetime | None = None
    # External dataset folder for pre-drop battle PNGs and `worlds.tsv`; None disables it.
    screens: Path | None = None
    screen_prefix: str = ""

    _screens_day: int = PrivateAttr(default=0)
    _screens_night: int = PrivateAttr(default=0)
    _screens_unwritten: int = PrivateAttr(default=0)
    _screen_seq: int = PrivateAttr(default=0)

    _seen: LootOffer | None = PrivateAttr(default=None)
    # Whether the last frame `_scout` gave up on still had 下一個 on it, which
    # decides how the round is left: 結束戰鬥 is only on the screen while that
    # button is, and walking out of 正在搜尋對手 instead would pay for a battle
    # nothing is deployed in.
    _offered: bool = PrivateAttr(default=False)
    # Opponents `_scout` swapped out because their loot would not read. They are
    # skips like any other — a search fee each — so they belong in the report
    # rather than only in the log, which is the number a run is judged on.
    _swapped: int = PrivateAttr(default=0)
    # Unreadable opponents in a row across the series; see `UNREADABLE_OPPONENTS`.
    _unread_row: int = PrivateAttr(default=0)
    # Opponents in a row this search read under the thresholds; see `POOR_SKIPS`.
    _poor_row: int = PrivateAttr(default=0)
    # Whatever `_plan` settled on, kept so a run can be written down and replayed.
    _played: AttackPlan | NightPlan | None = PrivateAttr(default=None)
    # How far the village has moved on screen since the attack opened, which is
    # only ever the deliberate drag that frees up a flank. Every coordinate the
    # loop holds — the preset flanks, the plan's line and its spell points — is
    # drawn for a village in the middle of the screen, so once the camera moves
    # they are all read through this.
    _panned: tuple[int, int] = PrivateAttr(default=(0, 0))
    # Where each one-off card was sent by the tactic being played, and which
    # hero cards it has not reached yet. Both belong to one run of
    # `_play_tactic` and are reset by it: they are here rather than threaded
    # through `_act` because they are what the steps accumulate, and a step
    # signature carrying its own bookkeeping is one nobody can read.
    _sending: dict[int, tuple[int, int]] = PrivateAttr(default_factory=dict)
    _unsent: list[int] = PrivateAttr(default_factory=list)
    # When the last of those went down, which is what `_settle_drops` waits on
    # before it reads the health bars.
    _sent_at: float = PrivateAttr(default=0.0)
    # Cards the game really put something on the field for, which is a different
    # question from `_sending` and outlives it: that one is emptied by every
    # reading, and an `ability` step after one still has to know which heroes
    # are out there to fire.
    _onfield: list[int] = PrivateAttr(default_factory=list)
    # Whether anything at all left a card this round, which is a different
    # question from `_onfield` and the one `_outcome` needs: that list is the
    # one-off cards alone, so an army whose heroes are all being upgraded fills
    # nothing into it however many troops went out. Set wherever the loop
    # actually watched a card give something up — a health bar over a one-off
    # card, a troop row shorter than it was — and never inferred from a tap,
    # which the game swallows in silence often enough that `field_units` and
    # `live_cards` exist. Cleared per round in `_run_day` rather than with
    # `_onfield`, because a round can end before the tactic is ever reached.
    _deployed: bool = PrivateAttr(default=False)
    # Which card each named hero was sent to, so its own `ability` step can find
    # it again. The row itself says nothing about who is on which card.
    _named: dict[str, int] = PrivateAttr(default_factory=dict)
    # Hero cards an `ability` step tapped while their drop was still unread,
    # which `_settle_drops` taps again if its retry is what lands them.
    _owed: list[int] = PrivateAttr(default_factory=list)
    # What an earlier step of the tactic took from each troop or spell card,
    # which the last step of that kind takes off the count read at the opening.
    _spent: dict[int, int] = PrivateAttr(default_factory=dict)
    # The last frame `_battle_ended` looked at, and the line the tactic is being
    # played along. Both are here so the battle poll can spend the frame it was
    # taking anyway on a second question: is anything still sitting in a card.
    _last: bytes = PrivateAttr(default=b"")
    _line: list[tuple[int, int]] = PrivateAttr(default_factory=list)
    # This battle's tile lattice off the field model, and the troop line laid
    # by tile, which `_troop_line` pushes out a tile at a time.
    _lattice: Lattice | None = PrivateAttr(default=None)
    _tiles: TileFlank | None = PrivateAttr(default=None)
    # What this village's storages hold when full, read off their own tooltips
    # the first time a round reaches the village and kept for the rest of the
    # run. A storage only grows when a builder finishes upgrading one, which is
    # days apart, against six taps and three captures to ask again every round.
    _capacity: StorageCapacity | None = PrivateAttr(default=None)
    # The builder base's cart as the last trip found it, and the battles played
    # since that trip, None before the first; see `_visit_cart`.
    _cart: CartReport | None = PrivateAttr(default=None)
    _since_cart: int | None = PrivateAttr(default=None)
    # What the storages held before this round, as `_stood_down` read them; None
    # where the round never got that far. Two rounds' readings apart is what
    # the round between them brought home.
    _holding: VillageStock | None = PrivateAttr(default=None)
    # The stars this round's result screen settled on, None where it never did.
    _stars: int | None = PrivateAttr(default=None)
    # Why the last `_open_attack_menu` gave up, when the reason is worth more
    # than the round simply not finding its menu: a loading screen that
    # outlasted `SERVER_POLLS`, one that came back after a wait, or a stop that
    # landed during it. None is the ordinary failure.
    _stuck: AttackOutcome | None = PrivateAttr(default=None)
    # Rounds this runner has lost to the emulator back to back, which is what
    # tells a blip from an emulator that has gone. Consecutive rather than
    # total, and kept here because one runner plays one series: the series is
    # the scope the count is about. `commands._round` owns both ends of it.
    lost: int = 0

    @property
    def played(self) -> AttackPlan | NightPlan | None:
        """The plan this run actually used, once one has been settled on."""
        return self._played

    @property
    def holding(self) -> VillageStock | None:
        """What the storages held before this round."""
        return self._holding

    @property
    def capacity(self) -> StorageCapacity | None:
        """This village's ceilings, once a round has read them."""
        return self._capacity

    @property
    def cart(self) -> CartReport | None:
        """The builder base's cart as the last trip to it found it."""
        return self._cart

    @property
    def since_cart(self) -> int | None:
        """Builder base battles since that trip, whose elixir waits in the cart; None before the first."""
        return self._since_cart

    def screens_summary(self) -> ScreensSummary | None:
        """Counts of pre-drop battle screens written to `self.screens`, or None when disabled."""
        if self.screens is None:
            return None
        return ScreensSummary(
            folder=self.screens,
            day=self._screens_day,
            night=self._screens_night,
            unwritten=self._screens_unwritten,
        )

    @property
    def _ceiling(self) -> StorageCapacity:
        """The ceilings this run read, or none at all before it has read them.

        An empty one watches nothing, so a round that never reached the village
        to read its bars never stands the run down either — which is the same way
        an unreadable storage row is already treated.
        """
        return self._capacity or StorageCapacity()

    @property
    def _middle(self) -> tuple[int, int]:
        """Where the village is sitting now, which is what a drop is pushed away from."""
        return (SCREEN_CENTRE[0] + self._panned[0], SCREEN_CENTRE[1] + self._panned[1])

    def _onscreen(self, points: tuple[tuple[int, int], ...]) -> tuple[tuple[int, int], ...]:
        """Points drawn for a centred village, read against wherever the camera is now."""
        return tuple((x + self._panned[0], y + self._panned[1]) for x, y in points)

    def _spots(
        self, points: Sequence[ScreenPoint | TilePoint], cards: list[int]
    ) -> dict[int, tuple[int, int]]:
        """Where the plan wants each of these cards dropped, keyed by card.

        Left to right, one order per card, so a list shorter than the row simply
        leaves the cards past its end to the shared spot `_drop_singles` falls
        back to, as does a tile on a battle that gave no lattice.

        Every point goes through the same corrections the drop line does: the
        camera may have been dragged clear of the card row since the plan drew
        this against a centred village, and `push_out` at zero steps is what
        pulls it onto the map without otherwise moving it. That last one matters
        because the map is a diamond while the prompt hands the planner a
        rectangle — `x_pct` 2 to 98 by `y_pct` 12 to 77 — whose corners are off
        the board entirely. `clear_of_controls` alone holds a point inside that
        rectangle and no further, which is how a hero refused four times ended
        up at (30, 175) with the map spanning x 596 to 1004.
        """
        return {
            card: push_out(plan_point(point, self._panned, self._lattice), 0, self._middle)
            for card, point in zip(cards, points, strict=False)
            if isinstance(point, ScreenPoint) or self._lattice is not None
        }

    def _settle_ceilings(self, world: World) -> None:
        """Read this village's storage ceilings once a run and keep what it read.

        Kept for the rest of the run, because a storage only grows when a builder
        spends days upgrading one, while asking costs six taps and three
        captures. A read that came back partial is left unset rather than
        half-kept, so the next round simply asks again — see `read_ceilings`
        for why a partial one is worse than none, and for what the taps do.
        """
        # Nothing to measure against, so nothing worth six taps: `probe` and
        # `bounds` run at the default 0, and so does `attack --stop-at 0`.
        if self._capacity is not None or not self.stop_at:
            return
        self._capacity = self.read_ceilings(world)

    def _visit_cart(self, home: bytes) -> bytes:
        """Go to the builder base's cart on a run's first round and every `CART_EVERY` battles.

        Hands back the village as the trip left it, since a payout moves elixir
        into the storages, or `home` itself when no trip was due.

        **The cart is that village's third storage.** Every battle there pays
        its defence reward into it, and it waits there until 收集 is pressed —
        so the trip empties it into the storages while they have room, and past
        a full 聖水 storage, where the game greys that button and keeps paying
        in, it reads how full the cart is instead. `_stood_down` decides a full
        village's stop on that reading, whichever trip took it last.

        **One schedule for both jobs**, and the first round always goes: a run
        can start with a cart already holding most of its ceiling, and waiting
        `CART_EVERY` battles for the first trip would pay those battles into a
        cart with no room for them.

        **A trip that could not say how full the cart is goes again at once**,
        up to `CART_LOOKS` times, rather than being taken either way: a missed
        tap is no evidence of a full cart, and a cart that never reads must not
        keep full storages farming for ever. Inside the one visit rather than
        across rounds, because a series is started again around every loan and
        a count kept here would start from nothing each time.

        **A payout that filled the 聖水 storage is looked at again too**, since
        the storage took only what it had room for and the rest is still in the
        cart, behind a 收集 the game has now greyed. On 2026-11-17 a storage
        30 941 short of its ceiling took that much out of a full cart, the trip
        read as a cart with room, and five battles were played for nothing
        before the next trip read 1 600 000 of 1 600 000. The ceiling and not
        `stop_at`, because short of the ceiling the payout took the whole cart.
        """
        if self.world != "night":
            return home
        if self._since_cart is not None and self._since_cart < CART_EVERY:
            return home
        for look in range(1, CART_LOOKS + 1):
            self._cart = collect_cart(self.adb, self.display)
            # Only once a trip came back: one the emulator broke off raises
            # through here, and the next round has to go again rather than
            # decide a full village's stop on a cart nobody read.
            self._since_cart = 0
            if self._cart.capacity:
                break
            if self._cart.outcome == "collected":
                stock = read_builder_stock(self._frame("cart-paid"))
                ceiling = self._ceiling.elixir
                if stock is None or not ceiling or stock.elixir < ceiling:
                    break
                logger.info("The payout filled the 聖水 storage; looking at what the cart kept")
                continue
            logger.warning(
                "Look %d at the cart did not say how full it is (%s)", look, self._cart.outcome
            )
        return self._frame("home")

    def _cart_has_room(self) -> bool:
        """Whether the builder base's cart can still bank what a battle wins, by its last trip.

        Short of `stop_at` of its own ceiling it can, which is the share every
        storage is judged on. A trip that collected and left the 聖水 storage
        short of its ceiling emptied it; one that filled it was looked at again
        by `_visit_cart`. A cart that would not say after every
        look `_visit_cart` gave it is left out, which is what a ceiling nobody
        can read has always meant here: the storages decide alone.
        """
        cart = self._cart
        if cart is not None and cart.held is not None and cart.capacity:
            logger.info(
                "The storages are full; the cart held %d of %d %d battle(s) ago",
                cart.held,
                cart.capacity,
                self._since_cart or 0,
            )
            return cart.held * 100 < cart.capacity * self.stop_at
        if cart is not None and cart.outcome == "collected":
            logger.info(
                "The storages took %d out of the cart %d battle(s) ago; it has room",
                cart.elixir,
                self._since_cart or 0,
            )
            return True
        logger.warning("The cart would not say how full it is; the storages decide alone")
        return False

    def _in_front(self) -> None:
        """Raise `GameLeftError` unless the game still holds its display.

        **Asked before every input of a battle and after every capture of one**,
        on both villages, from the pinch that opens it to the wait that ends it.
        On 2026-11-27 the game left LDPlayer two seconds into a home battle, and
        the loop played on into the launcher behind it: the settled frame read as
        four heroes refused, their retries tapped the launcher's promotion icons,
        and the abilities and spells after them landed on a Play Store install
        sheet and a paid app's page. Frames could not have caught it, since a
        launcher, a store page and a viewer share nothing a reader could rule out.

        **And through the way in and the search**, whose waits take a launcher
        for a search still running: on 2026-12-28 the game crashed as the
        builder base's search began, the loop sat out all of `SEARCH_PATIENCE`,
        and 取消's spot opened an advert's install sheet. Not asked for a tap
        that follows a reading of the game's own screen, the result screen's
        among them; `uncovered` asks for its own presses.
        """
        if not self.adb.in_front(COC_PACKAGE, self.display):
            logger.warning("The game is no longer on screen; this round taps nothing more")
            raise GameLeftError

    def _look(self, label: str) -> bytes:
        """A capture with the game asked after it, so no reader judges another app's screen."""
        png = self._frame(label)
        self._in_front()
        return png

    def _battle_frame(self, label: str) -> bytes:
        """`_look`, and on the home village `BattleGoneError` where the frame draws no 放棄 plate.

        Every home battle frame from the scout screen on draws it; a frame
        without it is a result screen, a panel or a popup, where the tactic's
        taps would land on whatever that put up. The builder base draws none
        through its countdown, which is when its first drop goes, so there only
        the game is asked.
        """
        png = self._look(label)
        if self.world == "day" and not in_battle(png):
            raise BattleGoneError
        return png

    def _taps(self, points: list[tuple[int, int]], gap: float = TAP_GAP) -> None:
        """A burst of battle taps, sent only while the game still holds its display.

        Asked once for the burst: it is one shell command, and nothing stops it
        once sent, so the rest of a burst the game left in the middle of still
        goes out onto whatever replaced it. A burst is one card's worth: a troop
        card and up to `CARD_TAPS` drops, about 3 s, or a spell card's
        bottles and one more, `SPELL_PLACE_GAP` apart.
        """
        self._in_front()
        self.adb.tap_many(points, self.display, gap=gap)

    def _press(self, point: tuple[int, int]) -> None:
        """One tap, sent only while the game still holds its display."""
        self._in_front()
        self._tap(point)

    def _battle_ended(self, label: str) -> bool:
        """Whether the result screen is up, and the loot on the way past.

        A loot panel that will not read is not a battle that has ended, and this
        used to treat the two as one thing. Measured on a live battle sitting at
        69% with two stars and every rage still in its card, the gold row of
        485 715 resolved on no frame at all — the battlefield shows through the
        panel, its 48 arrives as a single 32 px span, and no cut through that
        reads as two digits — so the wait declared the battle over, left through
        a 回營 button that was not there, and the next round opened onto a battle
        still being fought. Five rounds of one recorded run went that way, each
        standing down with 畫面不在主村 while the battle behind it played itself
        out unattended.

        The green 回營 button needs no digits, which is the whole reason to ask
        it instead. The loot is still read on the way past, because whether
        anything was ever deployed is judged on the last reading anyone took —
        including the ones the abilities took, on a battle short enough that this
        poll never saw the panel at all.
        """
        png = self._look(label)
        view = read_scout(png)
        if view is not None:
            self._seen = view.loot
        self._last = png
        return battle_over(png)

    def _open_attack_menu(self) -> bytes | None:
        """Get to this village's attack menu, clearing whatever is covering the village.

        The village frame comes back with it. That is the one screen the
        storage bars are on, and the frame is already being taken here to check
        for the idle dialog, so reading the storages costs no extra capture.

        One method for both villages, because the way in is the same tap: 攻擊
        sits in the same corner on each, and what separates them is only which
        dialog it opens — `attack_menu_open` does not recognise the builder
        base's and `night_attack_menu` does not recognise the home village's.
        The game reopens on whichever village it was closed on, so a run
        pointed at one can find the other. It says so rather than crossing:
        nothing here sails, since crossing is `ai_coc world --day` / `--night`. A runner
        with no village named takes the first one it reads here.
        """
        self._stuck = None
        waited = False
        elsewhere = False
        # The game is asked ahead of every reader, since LDPlayer's launcher
        # reads as a dropped session. Not once this loop logged in again: that
        # can restart the game, and a starting game shows the launcher.
        look = self._look
        for _ in range(HOME_ATTEMPTS):
            home = look("home")
            if idle_disconnected(home):
                refuse_taken(home)
                logger.info(
                    "The session was dropped (idle, or the connection was lost); logging in again"
                )
                self.display = relogin(self.adb, self.display)
                look = self._frame
                # A login boots through 正在載入, and when `relogin` had to
                # restart, it returns before the village paints, so the next
                # frame here can be that screen: a fresh load, not a loaded game
                # dropped back, and it gets a fresh wait. The attempts bound
                # the round, not the stop.
                waited = False
                continue
            if loading_screen(home):
                if not self._wait_out_loading(waited):
                    return None
                waited = True
                continue
            if battle_over(home):
                logger.info("The last battle's result screen is still up; leaving it")
                self._leave_result()
                continue
            here = current_world(home)
            # **Something is over the village, and the 攻擊 tap below would land
            # on it.** The game puts full-screen popups up on its own — event
            # rewards, season passes, whatever is running that week — and the one
            # measured here held a run for 40 minutes: five attempts a round
            # tapping behind it, then 畫面不在主村, then the same again. Nothing
            # between rounds clears it either, since the world is picked once per
            # series. `uncovered` is the same step the crossing takes, and it is
            # safe for the same reason — it presses `back` only on a frame that
            # is not a village, and never on a battle.
            if here is None:
                uncovered(self.adb, self.display)
                continue
            # **The other village ends the series rather than being sailed to**,
            # and only on two readings in a row: it stops an overnight run, and
            # one frame is not enough to stop one on.
            if self._elsewhere(here):
                if elsewhere:
                    logger.warning(
                        "The game is on the %s village and this series plays the %s one; "
                        "`ai_coc world --day` / `--night` changes villages",
                        here,
                        self.world,
                    )
                    self._stuck = "other_village"
                    return None
                elsewhere = True
                continue
            elsewhere = False
            # The one moment the run is known to be standing on the right
            # village with nothing over it, which is what tapping the storage
            # bars needs. Past here the attack menu is up and the bars are behind
            # it; before here the frame might be a result screen or the other
            # village. It reads once and every round after this costs nothing.
            self._settle_ceilings(here)
            # The builder base's cart is looked in here for the same reason: it
            # is a place on that village's map, and past this tap the dialog is
            # over it. A trip moves elixir into the storages, and `_stood_down`
            # reads them off the frame this hands back.
            home = self._visit_cart(home)
            self._press(HOME_ATTACK)
            time.sleep(2)
            opened = attack_menu_open if here == "day" else night_attack_menu
            menu = self._frame("attack-menu")
            if opened(menu):
                self._note_stars_reset(menu)
                return home
            # Never `back` here: on a clear village that is 確定退出遊戲嗎, one
            # tap away from closing the game. A building panel left open does
            # not cover the 攻擊 button in the corner anyway, so the tap above
            # only needs the panel to swallow one press and then retries.
            time.sleep(HOME_RETRY_DELAY)
        return None

    def _note_stars_reset(self, menu: bytes) -> None:
        """Put the daily bonus stars' next reset on the journal, where the menu names it.

        The countdown leaves its seconds out, so the minute under way is added:
        whoever wakes at this must not find the old stars still standing. Not
        read at all while the reset already known is ahead.
        """
        now = datetime.now().astimezone()
        if self.stars_reset is not None and self.stars_reset > now:
            return
        left = stars_reset_in(menu)
        if left is None:
            return
        reset = self.stars_reset = now + timedelta(seconds=left + 60)
        logger.info(
            "The daily stars reset at %s",
            f"{reset:%m-%d %H:%M:%S}",
            extra={"journal": StarsReset(reset_at=reset)},
        )

    def _elsewhere(self, here: World) -> bool:
        """Whether the village on screen is not this series', taking it for one when none was named."""
        if self.world is None:
            logger.info("Playing the %s village, the one the game is on", here)
            self.world = here
            self.plan = self.settled.get(here)
        return here != self.world

    def _wait_out_loading(self, again: bool) -> bool:
        """Sit on 正在載入 until the game leaves it; False when the wait ended without it.

        Nothing here taps, restarts or presses `back`, because none of those
        brings the server back: measured across two outages of 25 to 40
        minutes, a game restart and an emulator restart each left the bar
        where it was and the game came back on its own. What ends the wait is
        the screen changing — to a village, or to the dropped-session dialog
        the attempts above already know how to answer.

        Once per load, which is what `again` says: a game that loaded and
        then dropped back onto this screen is a server that is not staying
        up, and a second wait would be spent on exactly the outage the first
        one measured. A restart starts a new load and the caller clears the
        flag for it. Every way out is written to `_stuck` so the round's
        report says which it was, since a stop and a server that never
        answered are the two things a farming session most needs to tell
        apart.
        """
        if again:
            logger.warning("The loading screen is back; the server is not staying up")
            self._stuck = "server_flapping"
            return False
        logger.warning(
            "The game is on its loading screen; waiting for the server rather than tapping"
        )
        for poll in range(1, SERVER_POLLS + 1):
            if self.should_stop():
                logger.info("Stop requested while waiting for the game to load")
                self._stuck = "stopped"
                return False
            time.sleep(SERVER_POLL)
            if not loading_screen(self._frame("loading")):
                logger.info("The loading screen went after about %.0fs", poll * SERVER_POLL)
                return True
        minutes = SERVER_POLLS * SERVER_POLL / 60
        logger.warning(
            "Still on the loading screen after %.0f minutes; the server may be unreachable",
            minutes,
        )
        self._stuck = "server_loading"
        return False

    def _stood_down(self, home: bytes) -> AttackReport | None:
        """A report standing the run down on an idle slot or full storages, or None to carry on.

        **The builder and laboratory counters only where the run was asked to
        watch them**, and first, because that is the answer the run was started
        to wait for. They are drawn on the village this frame was just read as,
        so asking costs no capture; a counter that will not read plays the
        round, for the same reason an unreadable storage does.

        **Only the idle count decides, never the total**, because events add a
        builder or a research slot (drawn with a goblin face) and take it away
        again. **And any idle slot, not one more than the run started with**:
        `takeover` restarts this command around every loan and every side errand,
        and a count remembered here would take whatever freed up in the gap for
        the new starting line and never report it.

        Measured on the counters the 2026-10 overhaul put in the bottom right:
        `0/6` and `0/2` at home and `0/3` and `0/1` on the builder base, each
        matching the rows running on its panel. No frame with an idle slot has
        been read since.

        Asked before the search rather than after it, on both villages: a
        village with every storage full has nowhere to put what this run would
        win, and the search costs a fee on the home village and a wait on a
        live player on the builder base — one has run to five and a half
        minutes. **Every** storage, not any: a battle brings home three
        resources, so one of them being at the ceiling is no reason to stop
        earning the other two. An unreadable frame stops nothing, because a
        village that cannot be read is not evidence of a full one.

        The ceilings are this village's own, read off its bars by
        `_settle_ceilings`, which is what lets one percentage serve both. The
        builder base reads two rows, because what sits at its third is the
        gems bar — and its cart is the third storage there, by `_cart_has_room`.
        """
        if self.until_idle:
            for role, freed in FREED.items():
                if role not in self.until_idle:
                    continue
                counted = plate_count(home, role)
                if counted is None:
                    logger.info("The %s counter would not read; playing the round", role)
                    continue
                if counted[0] > 0:
                    logger.info("The %s counter reads %d/%d idle; farming stops", role, *counted)
                    self.adb.back(self.display)
                    return AttackReport(world=self.world, outcome=freed)
                logger.info("The %s counter reads %d/%d idle; farming on", role, *counted)
        stock = (read_stock if self.world == "day" else read_builder_stock)(home)
        self._holding = stock
        if stock is None:
            return None
        full = self._ceiling.full(stock, self.stop_at)
        if not full:
            return None
        if self.world == "night" and self._cart_has_room():
            return None
        held = f"金幣 {stock.gold}／聖水 {stock.elixir}"
        if self.world == "day":
            held += f"／黑水 {stock.dark}"
        logger.info("Storage limit reached (%s); farming stops with %s", "/".join(full), held)
        self.adb.back(self.display)
        return AttackReport(world=self.world, outcome="stock_full")

    def _leave_result(self) -> None:
        """Tap 回營 until the result screen has actually gone.

        One tap was not enough and cost four runs in a row. The loot panel
        vanishes as the result screen starts animating in, so a tap fired the
        moment the panel stops reading lands before the button is alive; the
        village then stayed covered and every following run stood down with
        畫面不在主村 without ever attacking.

        **A screen that will not answer 回營 gets `back` rather than another
        round of the same tap.** The game puts its own popups over the result —
        an event reward page, a season pass, whatever it is running that week —
        and those close on a red X in their own corner, so tapping where 回營
        would be does nothing at all however many times it is tried. Measured
        live, one of them held a run for 40 minutes: `battle_over` read its green
        tick marks as the button, every attempt tapped an empty patch of screen,
        and 18 rounds went by reporting 畫面不在建築大師基地 while a battle it
        had already matched into ran out underneath. `back` is safe here for the
        reason it is safe in `uncovered`: this is only reached on a frame that
        read as a result screen, which is never a clear village.
        """
        for _ in range(RESULT_ATTEMPTS):
            if not battle_over(self._frame("result")):
                return
            self._tap(RETURN_HOME)
            time.sleep(RESULT_RETRY_DELAY)
        # Read again before pressing. The last tap of that loop is unchecked, and
        # it is the one most likely to have worked — the button only comes alive
        # once the stars have flown in, which is what the retries are for. On a
        # village that has just come back, `back` is 確定退出遊戲嗎.
        if not battle_over(self._frame("result")):
            return
        logger.warning("回營 will not close this screen; pressing back at whatever is over it")
        self.adb.back(self.display)
        time.sleep(RESULT_RETRY_DELAY)

    def _fallback_day(self) -> AttackPlan:
        """The home village's plan where `ai` is not asked or fails."""
        plan = self.fallbacks.get("day")
        return plan if isinstance(plan, AttackPlan) else plans.default_day()

    def _fallback_night(self) -> NightPlan:
        """The builder base's plan where `ai` is not asked or fails."""
        plan = self.fallbacks.get("night")
        return plan if isinstance(plan, NightPlan) else plans.default_night()

    def _plan(self, frame: bytes, rage_count: int, freeze_count: int) -> AttackPlan | None:
        """The plan for this opponent: the one handed in, the AI's, or the village's fallback.

        Falling back to a written-out plan rather than to constants is what makes
        the default readable and editable; it began as the tactic the loop used
        to hold in `DEPLOY_LINES` and a fixed grid of rage points.
        """
        if isinstance(self.plan, AttackPlan):
            logger.info("Playing the plan handed in: %s", self.plan.reason or "no reason given")
            self._played = self.plan
            return self.plan
        if self.ai is None:
            self._played = self._fallback_day()
            return self._played
        try:
            plan = self.ai.generate_structured(
                PLAN_PROMPT.format(rage_count=rage_count, freeze_count=freeze_count),
                AttackPlan,
                frame,
                PLAN_TIMEOUT,
            )
        except Exception:
            logger.warning(
                "Attack planning failed; falling back to the configured plan", exc_info=True
            )
            self._played = self._fallback_day()
            return self._played
        # **Its timings are kept, and they used to be thrown away.** The reason
        # given was that a still frame says nothing about how long this machine
        # takes to put an army down — true, and beside the point, because what
        # the numbers are really about is how long the army takes to *walk*.
        # That is a property of the village on the frame: how far the drop line
        # is from the first wall, how deep the defences sit, whether the push
        # has to cross open ground. The table they fell back to was a set of
        # constants somebody chose without seeing any village at all, so the
        # exchange was a guess made with the layout in hand for one made
        # without it.
        self._played = plan
        # The whole tactic on one line, in the order it will be played, because
        # that is the question a bad battle asks first: what did it mean to do.
        logger.info(
            "Plan: from %s — %s (%s)",
            plan.deploy_from,
            " → ".join(_reads(step) for step in plan.steps),
            plan.reason,
        )
        return plan

    def _scout(
        self, timeout: float = 30, leaving: LootOffer | None = None
    ) -> tuple[ScoutView | None, bytes] | None:
        """Poll until an opponent is on screen; 正在搜尋對手 reads as nothing at all.

        `leaving` is the loot of the opponent 下一個 was just pressed on, which
        can still be on screen for a moment and is not a new opponent; see
        `NEXT_SETTLE`.

        A None view is an opponent whose loot will not read, handed back to be
        attacked blind after `UNREADABLE_OPPONENTS` such in a row.

        The frame comes back with the view because `_settle_zoom` measures the
        village on it before the pinch; the card row is read later, off the
        frame taken after the pinch.

        **An opponent whose loot will not read is not an empty search**, and
        waiting on one is the expensive way to find that out: the countdown is
        running the whole time, and when it ends the game starts the battle
        whether anything was deployed or not. `skip_offered` is what tells the
        two apart, since the 下一個 button needs none of the digits, and the
        answer to the second is to ask for another opponent rather than to stand
        there. Each skip leaves the rest of the window to the one that follows.

        Running out of window is a different screen from the one this used to
        give up on, and `_offered` is what says so. The timeout used to land on a
        countdown that had already expired; now it can land on an opponent that
        arrived seconds ago with most of its own still to run, so the caller has
        to leave through 結束戰鬥 rather than walk away. **What that flag means
        is an opponent on screen rather than a button that has painted**: the
        two came apart once a frame could be refused for still fading, and it
        is the countdown that makes leaving unsafe, not the button.

        **And the first frame that answers is not the first frame with an
        opponent on it**, which is what `panel_drawn` is here for. The game
        fades the whole screen up around a new opponent, and a frame caught in
        that fade reads as an opponent that cannot be skipped — the caller's
        signal for a countdown that has expired, which it answers by attacking
        whatever the loot says. See `panel_drawn` for what that cost.
        """
        deadline = time.monotonic() + timeout
        settled = time.monotonic() + NEXT_SETTLE
        unconfirmed: LootOffer | None = None
        unread = 0
        while time.monotonic() < deadline:
            png = self._look("scout")
            view = read_scout(png)
            if view and _same_opponent(view.loot, leaving) and time.monotonic() < settled:
                logger.info("Still the opponent 下一個 was pressed on; waiting for the next one")
                time.sleep(1)
                continue
            if view:
                # Said out loud and with its number, because `read_scout` has
                # already logged the loot this is about to throw away and a
                # silent refusal leaves a log showing a reading that was
                # believed. Only `--debug` would answer it afterwards, and
                # that is off by default. The peak is what makes the line worth
                # more than the fact: a run whose refusals all sit near the
                # line is a threshold to argue with, one at 120 is a fade.
                peak = panel_peak(png)
                if peak >= PANEL_DRAWN_BRIGHTNESS:
                    # **The one observation that separates the two meanings of
                    # an absent 下一個**, said where it was made. A countdown
                    # that has really ended and a screen that has not finished
                    # painting both take the button away, and the caller
                    # answers the first by attacking whatever the loot says.
                    # Its own line cannot carry this: `can_skip` is what the
                    # reason there is derived from, so printing it beside the
                    # reason is one bit twice.
                    #
                    # **And it is believed on the second frame, not the first.**
                    # A new opponent's panel can be drawn before its button:
                    # measured 2026-09-26, a frame with the countdown at 30 秒
                    # and the screen still hazy peaked at 240 with a pale button
                    # that read as none, and the loop attacked an opponent under
                    # the thresholds as if its countdown had ended. A countdown
                    # that has ended stays ended, so one more frame costs a
                    # second and settles which of the two this is. The window
                    # can run out while it waits, and this is an opponent on
                    # screen, so `_offered` says so before looking again.
                    if not view.can_skip and view.loot != unconfirmed:
                        logger.info(
                            "下一個 is not on screen yet; looking again before calling "
                            "this opponent's countdown over"
                        )
                        unconfirmed = view.loot
                        self._offered = True
                        time.sleep(1)
                        continue
                    if not view.can_skip:
                        logger.info(
                            "下一個 is not on screen and the panel is drawn at %d, "
                            "so this opponent's countdown really has ended",
                            peak,
                        )
                    self._unread_row = 0
                    return view, png
                logger.info(
                    "The scout screen is still fading in (panel peak %d, drawn is %d); "
                    "that reading is not believed",
                    peak,
                    PANEL_DRAWN_BRIGHTNESS,
                )
            # **A frame refused for still fading is an opponent all the same**,
            # and `_offered` is what stops the caller walking away from one. The
            # button has not painted, so `skip_offered` says no on exactly the
            # frames this now declines to act on — and a timeout landing there
            # would leave a live countdown to start the battle without an army,
            # which is what this flag exists to prevent. A panel that resolved
            # is an opponent on screen whether or not it has finished painting.
            self._offered = skip_offered(png) or view is not None
            unread = unread + 1 if self._offered else 0
            if unread >= UNREADABLE_SKIPS and self._unread_row >= UNREADABLE_OPPONENTS:
                logger.warning(
                    "%d opponents in a row would not read their loot, nor would this one: "
                    "attacking it without the thresholds. The loot reader needs fixing",
                    self._unread_row,
                )
                self._unread_row = 0
                return None, png
            if unread >= UNREADABLE_SKIPS:
                self._unread_row += 1
                self._poor_row = 0
                logger.warning(
                    "An opponent is on screen but %d frames running would not read its loot, "
                    "or would not finish painting; asking for another rather than letting the "
                    "countdown start the battle",
                    unread,
                )
                self._tap(NEXT_TARGET)
                self._swapped += 1
                unread = 0
            time.sleep(1)
        return None

    def _flank[Plan: (AttackPlan, NightPlan)](
        self, battle: bytes, plan: Plan
    ) -> tuple[tuple[tuple[int, int], ...], Plan | AttackPlan]:
        """The line to deploy along, and the plan to play along it.

        **A plan is laid on this battle's own lattice**, on either village,
        each read by its own field model. The model reads the frame the camera
        stands on for the first drop: its lattice places every tile the plan
        names, and its refused ground places the troops, on the straight line
        `troop_tiles` lays one line outside it along the plan's stretch of the
        map's edge, which is the plan's `tile_span`, or for a plan drawn in
        screen points the edge its line runs beside (`screen_span`). A frame
        that gives no lattice plays a home plan on the reference camera
        (`plans.on_screen`) and a builder base plan on its preset flank, and a
        stretch where no refused ground reads lays the troops along the plan's
        preset flank; each says why in the log.

        **Nothing is probed first, and that is deliberate.** This used to drop
        three troops at the ends and middle of a candidate line and ask whether
        a card drained, walking through all four preset flanks until one took
        them. Three troops is three troops sent to die alone in front of the
        defences, before the army that was meant to cover them exists — and it
        was paid on every battle, whether or not the line was ever in doubt.

        What is left costs nothing: the camera is dragged clear of the card row
        when the flank needs the room. A line the village has grown over is then
        answered by `_spread_troops`, which pushes it out when a whole pass
        drains nothing — the same backstop that was always underneath the
        probing, now carrying it alone.
        """
        screen = plans.on_screen(plan) if isinstance(plan, AttackPlan) else plan
        battle = self._clear_flank(battle, deploy_candidates(screen)[0])
        self._keep_opening(battle)
        self._lattice = self._tiles = None
        flank = self._onscreen(deploy_candidates(screen)[0])
        field = read_field(battle, "day" if isinstance(plan, AttackPlan) else "night")
        if isinstance(field, str) and isinstance(plan, NightPlan):
            logger.warning(
                "No lattice off this battle (%s); the troops take the preset flank", field
            )
            return flank, plan
        if isinstance(field, str):
            logger.warning(
                "No lattice off this battle (%s); the plan plays on the reference camera", field
            )
            self._played = screen
            return flank, screen
        self._lattice, no_deploy = field
        self._tiles = troop_tiles(
            no_deploy, self._lattice, plan.tile_span or screen_span(flank, self._lattice)
        )
        if self._tiles is not None and (ends := tile_line(self._tiles)) is not None:
            return ends, plan
        return flank, plan

    def _keep_opening(self, frame: bytes) -> None:
        """Keep the frame the first drop follows, recorded or not, and say how far the camera stood off.

        It is the one frame a tactic can be drawn on afterwards (`ai_coc
        draw --run`, which reads this line): the camera has settled, the card
        row is whole and nothing is out yet. One name for the whole run, so a
        farming series holds its newest battle's alone rather than one a round.
        A frame that will not write is said and left, since it is not worth a battle.
        """
        if self.adb.frames is None:
            return
        try:
            self.adb.frames.write(OPENING_FRAME, frame)
        except OSError:
            logger.warning("The frame before the first drop would not write", exc_info=True)
            return
        logger.info(OPENING_LINE, OPENING_FRAME, self._panned)

    def _write_screen_png(
        self, folder: Path, prefix: str, taken: set[str], frame: bytes
    ) -> Path | None:
        """Write `frame` to the next unused `<prefix>-<NNNN>.png`, never overwriting existing files."""
        for _ in range(SCREEN_SEQ_ATTEMPTS):
            self._screen_seq += 1
            stem = f"{prefix}-{self._screen_seq:04d}"
            if stem in taken:
                continue
            candidate = folder / f"{stem}.png"
            created = False
            try:
                with candidate.open("xb") as handle:
                    created = True
                    handle.write(frame)
            except FileExistsError:
                continue
            except OSError:
                if created:
                    with suppress(OSError):
                        candidate.unlink()
                logger.warning("Attack screen %s would not write", candidate, exc_info=True)
                return None
            return candidate
        logger.warning(
            "No free attack screen name under %s after %d attempts", folder, SCREEN_SEQ_ATTEMPTS
        )
        return None

    def _keep_screen(self, frame: bytes, world: World, stage: int | None = None) -> None:
        """Keep one pre-drop battle screen in `self.screens` and record it in `worlds.tsv` and the journal."""
        if self.screens is None:
            return
        folder = self.screens
        worlds_path = folder / WORLDS_TSV
        try:
            folder.mkdir(parents=True, exist_ok=True)
            taken = _existing_world_stems(worlds_path)
        except OSError:
            self._screens_unwritten += 1
            logger.warning("Screen folder %s is not writable", folder, exc_info=True)
            return
        prefix = (
            self.screen_prefix
            or (self.adb.frames.directory.parent.name if self.adb.frames is not None else "")
            or "attack"
        )
        path = self._write_screen_png(folder, prefix, taken, frame)
        if path is None:
            self._screens_unwritten += 1
            return
        try:
            _append_world_entry(worlds_path, path.stem, world)
        except OSError:
            with suppress(OSError):
                path.unlink()
            self._screens_unwritten += 1
            logger.warning(
                "Failed to update %s; removed %s to keep worlds.tsv consistent",
                worlds_path,
                path,
                exc_info=True,
            )
            return
        if world == "day":
            self._screens_day += 1
        else:
            self._screens_night += 1
        logger.info(
            "Kept %s screen %s",
            world,
            path,
            extra={"journal": ScreenKept(frame=path, world=world, stage=stage)},
        )

    def _spread_troops(
        self, troops: list[int], anchors: tuple[tuple[int, int], ...], pushed: int
    ) -> list[tuple[int, int]]:
        """Empty the troop cards along the flank; returns the line ending up in use.

        Probing the ends is not enough on its own: the village is a diamond, so
        the ground around it is not convex and a line whose ends are both clear
        can still cut through it. A pass that empties nothing at all is a line
        the village has grown over, so the flank is pushed out for the passes
        that follow.

        A pass is judged on the cards, not on the screen. The red warning was
        what drove this before, and it pushed the flank out twice in every one
        of six recorded runs — never for a refusal, always because the last pass
        over-taps a card that has just emptied and the game answers 請選擇其他
        兵種 in the same red as the boundary warning.

        `pushed` carries on from where the caller left off. Restarting it at
        zero made the first push land back on the line already in use, so a real
        refusal was answered by moving nothing at all.
        """
        remaining = list(troops)
        line = self._troop_line(anchors, pushed)
        shot = self._battle_frame("before-pass")
        for index in range(DEPLOY_PASSES):
            # **A counted card says how many taps it wants, in its own corner.**
            # Tapping that many plus one empties it, where a fixed pass spends
            # whatever is left of its circuits on ground with nothing selected:
            # measured on a row of x9, x3 and x2 against a 24-tap pass, 58 of
            # its 72 drops land on nothing, and reading the two that will read
            # takes the row from 75 taps to 34 — about 2.5 s of a ten-second
            # deployment.
            #
            # The reading comes off the newest frame there is, so a second pass
            # asks what the first one left rather than what the card started
            # with. `None` is a corner the artwork swallowed — measured, the
            # pale card of those three merged its `x` into the background and
            # came back with one 25 px span matching nothing — and that falls
            # back to the full pass, which is what the fixed count was for.
            #
            # **`CARD_TAPS` is still a ceiling, because this reader fails high.**
            # A four-pixel sliver of card art past the last digit matches a `1`
            # inside tolerance on some frames and not others: across three
            # committed fixtures the same x12 card reads 12, None and 121. Taken
            # at face value the last of those is 122 drops in one burst, about
            # 7.6 s, more than double what reading the count saves and with
            # every hero waiting behind it. Clamped, a genuinely larger card
            # loses nothing — it takes another pass, exactly as it used to.
            held = {x: card_count(shot, x) for x in remaining}
            for card, x in enumerate(remaining):
                count = held[x]
                drops = drop_points(
                    line,
                    index * len(remaining) + card,
                    min(count + 1, CARD_TAPS) if count else DROPS_PER_PASS,
                )
                self._taps([(x, CARD_ROW_Y), *drops])
            time.sleep(DROP_SETTLE)
            before, shot = shot, self._battle_frame("pass")
            drained = card_drained(before, shot, remaining)
            self._deployed |= bool(drained)
            if not drained and pushed + 1 < DEPLOY_ATTEMPTS:
                pushed += 1
                logger.info("The whole pass landed nothing; flank pushed out to %d", pushed)
                line = self._troop_line(anchors, pushed)
            remaining = live_cards(shot, remaining)
            logger.info("%d troop card(s) still hold something", len(remaining))
            if not remaining:
                break
        return line

    def _troop_line(
        self, anchors: tuple[tuple[int, int], ...], pushed: int
    ) -> list[tuple[int, int]]:
        """The points troops are poured over, `pushed` steps out: a tile at a time on a tile plan's own line, `PUSH_STEP` away from the village otherwise.

        A tile line stays straight and on the map, stopping `EDGE_INSET` short of its edge.
        """
        if self._tiles is not None:
            return deploy_line(LINE_POINTS, *(tile_line(self._tiles, pushed) or anchors))
        return deploy_line(LINE_POINTS, *push_line(anchors, pushed, self._middle))

    def _landed(
        self, before: bytes, after: bytes, cards: list[int]
    ) -> tuple[list[int], list[int]]:
        """Which of these one-off cards landed, and which of those drew a health bar.

        The card is the evidence and the screen is not. A hero keeps its card
        once it is down — the card becomes the ability button — so what says it
        landed is the health bar the game draws over it; a card that greys out
        instead is what the second test is for.

        This used to answer the red warning banner, which cannot say it: a tap
        inside the boundary is as often swallowed in silence, so every hero came
        back "landed" whether it went down or not. One recorded run reported
        four of four while the fourth never left its card.

        **The bar says a unit is on the field, not that the unit is a hero.**
        It was read as the second for a while, because a leading card is a hero
        on any army carrying no siege machine and nothing else on the row tells
        the two apart — neither shows an `xN`, and both sit in the same group.
        Measured on a recorded run, the game draws a bar over a siege machine
        too, so the caller counts the plan's own heroes instead; see `_deploy`.
        """
        on_field = field_units(after, cards)
        # Both readings are taken once. Asking `live_cards` inside the
        # comprehension decoded the whole screenshot again for every card it
        # walked, which on a row of four heroes is four PNG decodes nobody wanted.
        was_live, still_live = live_cards(before, cards), live_cards(after, cards)
        emptied = [card for card in was_live if card not in still_live]
        return [card for card in cards if card in on_field or card in emptied], on_field

    def _drop_singles(
        self,
        cards: list[int],
        line: list[tuple[int, int]],
        what: str,
        wanted: dict[int, tuple[int, int]] | None = None,
        refused: list[tuple[int, int]] | None = None,
    ) -> tuple[list[int], list[int]]:
        """Every one-off card onto its own spot at once, retried as a group where refused.

        Hands back what landed and, of that, which cards the game drew a health
        bar over; `_landed` is where both are read.

        They used to go down one at a time, each paying a capture to frame the
        drop, a settle and another capture to judge it — three and a half seconds
        a card, so four heroes spent seventeen seconds arriving while the troops
        they were meant to follow were already under fire. Measured live, one
        burst carrying the siege machine and all four heroes put every one of
        them on the field, so the whole row goes in one shell round-trip and only
        the cards the game did not take are offered another spot.

        **`wanted` is what lets heroes do different jobs in one attack.** They
        all used to go on the same spot, which can only express "everyone
        follows the troops" — where a village usually wants one or two walking
        the outside to clear the stray buildings that pull an army off course
        and the rest going in behind the push. It goes **ahead of** the shared
        ladder rather than replacing its first rung: a point the game refused
        once is not worth insisting on, but the rung it would have displaced is
        the midpoint the troops have already been spread along, which the game
        accepts, which is the one spot with evidence behind it. Overwriting it
        cost a named hero both that spot and one of its retries.

        Getting the verdict wrong is not free, which is what the settle is for: a
        second tap on a hero already on the field is its ability, so a drop
        wrongly called refused burns the cloak or the tome and leaves the
        schedule tapping a card that has nothing left to give.

        `refused` is where these cards were already turned away, and a rung
        within `REFUSED_NEAR` of one is skipped: the midpoint's evidence is the
        troops landing there, and a card refused a tile away is evidence against.
        """
        landed: list[int] = []
        onfield: list[int] = []
        skipped: list[int] = []
        pending = list(cards)
        shared = [
            spot
            for spot in single_spots(line, self._middle)
            if all(math.dist(spot, gone) > REFUSED_NEAR for gone in refused or [])
        ]
        # Where every card goes on each attempt in turn. A card the plan did not
        # name falls straight through to the shared spot of that round.
        rounds = [dict.fromkeys(cards, spot) for spot in shared]
        if wanted:
            rounds.insert(0, {card: wanted.get(card, shared[0]) for card in cards})
        # Where the last card actually went, which is not the spot the loop
        # happens to be holding when it stops: it breaks at the top of the next
        # iteration, so by then it has already moved past the one that worked.
        worked = line[len(line) // 2]
        for aim in rounds:
            if not pending:
                break
            before = self._battle_frame("before-drop")
            # A card already grey has nothing left to send: its unit is on the
            # field, or died there, under a bar `field_units` did not read as one.
            # Measured 2026-10-08, a queen that landed straight into a red bar was
            # retried four times on her grey card, twelve seconds the abilities
            # and every spell after them waited out.
            live = live_cards(before, pending)
            spent = [card for card in pending if card not in live]
            if spent:
                logger.info(
                    "%d %s card(s) already spent, not sent again: %s", len(spent), what, spent
                )
                landed += spent
                skipped += spent
                pending = [card for card in pending if card in live]
                if not pending:
                    break
            self._taps(
                [tap for card in pending for tap in ((card, CARD_ROW_Y), aim[card])],
                gap=SINGLE_DROP_DELAY,
            )
            time.sleep(HERO_SETTLE)
            down, bars = self._landed(before, self._battle_frame("dropped"), pending)
            landed += down
            onfield += bars
            pending = [card for card in pending if card not in down]
            if down:
                # One of the spots that worked rather than the shared one, since
                # on the first attempt each card may have gone somewhere of its
                # own. It is a sample for the log, not the whole answer.
                worked = aim[down[0]]
            if pending:
                # Each card's own spot rather than one shared name for them all:
                # on the round the plan aimed, they went to different places, and
                # a recorded run read afterwards would otherwise point at a
                # coordinate the card was never sent to.
                logger.info(
                    "%d %s card(s) took nothing: %s",
                    len(pending),
                    what,
                    ", ".join(f"{card} at {aim[card]}" for card in pending),
                )
        for card in pending:
            logger.warning("The %s card at %d never landed; its unit stays put", what, card)
        # Only the cards actually sent: a spent one never went to `worked`, and
        # its own line above already says so.
        if len(cards) > len(skipped):
            logger.info(
                "%d of %d %s card(s) landed at %s",
                len(landed) - len(skipped),
                len(cards) - len(skipped),
                what,
                worked,
            )
        return landed, onfield

    def _wait_for_battle(self) -> bytes | None:
        """Hold until the scout countdown ends, and hand back the first battle frame.

        The 下一個 button going away is the countdown ending, which is what
        `can_skip` reads. The frame comes back so the caller does not pay for
        another capture. Only `probe` and `bounds` wait; the attack deploys into
        the countdown, which starts the battle (see `_deploy`).

        A panel that stops reading ends the wait rather than extending it. It is
        the countdown *still running* that is worth waiting out; an unreadable
        screen says nothing either way, and sitting on it would spend a quarter
        of the battle to learn nothing, where deploying at least might land.
        """
        unreadable = 0
        for _ in range(COUNTDOWN_ATTEMPTS):
            png = self._frame("waiting")
            view = read_scout(png)
            if view is not None and not view.can_skip:
                return png
            unreadable = 0 if view else unreadable + 1
            if unreadable >= UNREADABLE_ATTEMPTS:
                logger.warning("The loot panel will not read; deploying without waiting further")
                return None
            time.sleep(1)
        logger.warning("The scout countdown never ended; deploying without a battle frame")
        return None

    def _pan(self, frame: bytes, drift: tuple[int, int]) -> bytes:
        """Drag the battle camera, and write down how far it really went.

        Every coordinate the loop holds is drawn for a village in the middle of
        the screen, so a camera that moves has to be recorded or all of them
        point somewhere else. `_panned` is that record and `_onscreen` is how
        everything reads it.
        """
        self._in_front()
        self.adb.swipe(
            SCREEN_CENTRE,
            clear_of_controls((SCREEN_CENTRE[0] + drift[0], SCREEN_CENTRE[1] + drift[1])),
            CAMERA_DRAG_MS,
            self.display,
        )
        time.sleep(CAMERA_SETTLE)
        moved = self._look("camera")
        shift = view_shift(frame, moved, drift)
        if shift is None:
            # **Left alone rather than folded in as nothing.** A box with
            # nothing in it cannot say whether the game took the drag, so both
            # answers are guesses — this one bounds the error by the drag the
            # loop itself asked for, where believing the tie-break's pick put it
            # 1.4x the drag out: measured, `_clear_flank`'s (0, -110) answered
            # (0, -154), and only its upward mirror happened to answer (0, 0).
            logger.warning(
                "Dragged the camera by %s and could not read how far it went; "
                "every coordinate is still read against %s",
                drift,
                self._panned,
            )
            return moved
        self._panned = (self._panned[0] + shift[0], self._panned[1] + shift[1])
        logger.info(
            "Dragged the camera by %s; the village moved %s, now %s off where the battle opened",
            drift,
            shift,
            self._panned,
        )
        return moved

    def _settle_zoom(self, frame: bytes) -> bytes:
        """Put the camera back at the far limit, and say whether it had left.

        **Asked for rather than checked**, because there is nothing to check
        against: the game reports no zoom level, and every attempt to read one
        off a frame here was defeated by something else moving in it — the
        deployment boundary shrinks as buildings fall, the village ground gets
        covered by whatever panel the game feels like opening. What is known is
        that zooming out past the far limit does nothing at all, so the way to
        be there is to ask, every round, without knowing where you were.

        The report afterwards is the other half, and it goes by **the height of
        the deployment boundary before the pinch**. That is the one measurement
        of this that survived contact with a live run:

        - **Not the width.** Every round faces a different opponent, and their
          villages are their own widths — swept over one day the widths ran 909
          to 1560 while nothing was wrong.
        - **Not the frame's byte length.** Tried first, and it cried wolf on its
          second live round: 30 KB apart with the village measuring 549 and 559,
          which is two seconds of animation rather than a changed camera.
        - **The height.** A village too big for the screen is clipped top and
          bottom, so it reads short whatever the opponent's layout. Every
          healthy round of that day fell in 500 to 572; the one round that
          deployed nothing came back 411.

        An unreadable frame reports nothing rather than guessing. The pinch has
        already happened by then, so the correction never depends on it.

        **The report is the home village's alone, because the number is.** The
        builder base is a smaller map, so its boundary is shorter at the same far
        zoom and every stage of every night round read under the floor: swept
        over 47 recorded rounds, 50 of 50 readings warned, at 305 to 466 px,
        while the same day's 22 home rounds warned once, at 440. A check that
        fires on everything is worth less than no check, because it is what
        teaches a reader to skip the line that will matter.

        **A second constant is not the fix, and the spread is why.** Those
        healthy night readings run 161 px wide, which is already wider than the
        89 px between a healthy home village and the clipped one this floor was
        drawn from — so a clipped builder base would land inside the range of
        healthy ones and no pixel floor could separate them. Giving the night
        path its own number would only move the wrong answer. What it would take
        is a reading off a builder base that really is zoomed in, and nothing
        recorded here has one: the loop pinches out before every battle, so the
        camera is never left off the limit for a frame anyone kept.
        """
        before = village_box(frame)
        self._in_front()
        self.adb.zoom("out", ZOOM_PINCHES, COC_PACKAGE, self.display)
        if self.world == "day" and before is not None and before[3] - before[1] < ZOOM_CLIPPED:
            logger.warning(
                "The camera was not at the far zoom: the village measured %d tall before the "
                "pinch, against %d for one that fits on screen",
                before[3] - before[1],
                ZOOM_CLIPPED,
            )
        return self._look("zoomed")

    def _settle_camera(self, frame: bytes) -> bytes:
        """Put the village in the middle of the screen, and hand back what it looks like.

        Everything downstream reads the camera without being able to check it:
        `push_out` moves a drop away from the village, the preset flanks are
        screen coordinates, and the spell grid is spaced off the middle. The game
        does open every attack centred — measured across nine battles it was never
        more than 35 px out — but that is the sort of fact that is true until it
        is not, and a camera left anywhere else puts the whole army somewhere
        nobody asked for. This runs before the plan is drawn so the planner is
        looking at the same screen the drops will land on, which is also what
        keeps `_panned` to one meaning: the flanks and the plan are both drawn
        against a centred village, so one offset moves both.
        """
        for _ in range(CAMERA_ATTEMPTS):
            box = village_box(frame)
            if box is None:
                logger.info("The village will not measure; the camera is left where it is")
                return frame
            middle = ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
            drift = (SCREEN_CENTRE[0] - middle[0], SCREEN_CENTRE[1] - middle[1])
            if max(abs(drift[0]), abs(drift[1])) <= CAMERA_TOLERANCE:
                # The span goes in the log as well as the middle. Nothing here
                # can tell a zoomed camera from a village that is simply bigger,
                # because both make the box wider — but a run of battles whose
                # spans all move together is what a changed zoom would look like,
                # and that is only visible if the number was written down.
                logger.info(
                    "Village sits at %s, %s off the middle, spanning %dx%d",
                    middle,
                    drift,
                    box[2] - box[0],
                    box[3] - box[1],
                )
                return frame
            logger.info("Village sits at %s; dragging the camera by %s", middle, drift)
            # Not `_pan`: this drag ends with the village back in the middle, so
            # there is nothing for `_panned` to record. Recording it would send
            # every preset flank off by the drag, since a preset is drawn for a
            # centred village and the village is centred again by the time this
            # returns.
            self._in_front()
            self.adb.swipe(
                SCREEN_CENTRE,
                clear_of_controls((SCREEN_CENTRE[0] + drift[0], SCREEN_CENTRE[1] + drift[1])),
                CAMERA_DRAG_MS,
                self.display,
            )
            time.sleep(CAMERA_SETTLE)
            frame = self._look("camera")
        return frame

    def _clear_flank(self, frame: bytes, preset: tuple[tuple[int, int], ...]) -> bytes:
        """Drag the village clear of the card row so this flank has ground to drop on.

        Which way comes from the line about to be played rather than from the
        plan's own `deploy_from`, because that line is the plan's own drawing
        whenever `planned_line` accepts it, and the camera has to follow
        whichever is really being used.

        How much comes from where the village's own red line already reaches, so
        a village small enough to leave the flank room is left alone: dragging a
        camera that is fine only takes the room off the other side. Known and
        open (#65): the box that measures it barely follows the village, so in
        practice every battle drags, 86-102 px.
        """
        box = village_box(frame)
        if box is None:
            logger.info("The village will not measure; the camera stays where it is")
            return frame
        below = sum(y for _, y in preset) / len(preset) > SCREEN_CENTRE[1]
        wanted = (
            min(0, PLAYFIELD[3] - box[3] - FLANK_ROOM)
            if below
            else max(0, PLAYFIELD[1] - box[1] + FLANK_ROOM)
        )
        if not wanted:
            return frame
        logger.info("The %s flank has %d px too little ground", preset, abs(wanted))
        return self._pan(frame, (0, wanted))

    def _deploy(self, frame: bytes) -> None:
        """Play the plan's steps along one flank, and read once what the game refused."""
        # The runner outlives the round, so last round's line has to go before
        # this one can fail to draw a new one: `_dump_leftovers` reads it during
        # the battle wait, which is reached even by a round that deployed
        # nothing at all, and pouring along a line drawn for the village before
        # is worse than pouring nowhere.
        self._line = []
        # Zoom before centring, and not the other way round: centring measures
        # the village against the screen, so it has to be looking at the view
        # every one of those numbers was taken at.
        frame = self._settle_camera(self._settle_zoom(frame))
        groups = card_groups(frame)
        if not groups:
            logger.warning("No cards found on the battle row; nothing to deploy")
            return
        self._keep_screen(frame, "day")
        # The first group is the troops the attack is built on. Of what follows,
        # spells are held back for the village itself; `xN` is what separates
        # them, since spells carry a count and heroes and the siege machine do
        # not. The game then always orders what is left as siege machine first
        # and heroes after, so the leader is simply the first of them. Taking it
        # from the group boundary instead put four heroes in the vanguard: they
        # went down ahead of the troops with nothing covering them, and since
        # only the followers are scheduled, not one of their abilities was ever
        # fired. `day_cards` says which counted card is a troop all the same.
        troops, spells, singles = day_cards(frame, groups)
        freezes = freeze_cards(frame, spells)
        rages = [x for x in spells if x not in freezes]
        rage_count = sum(card_count(frame, x) or RAGE_BOTTLES for x in rages)
        # One apiece where the count is unreadable: the default plan carries one
        # freeze point, and asking for eight points for a single bottle would
        # only spend the battle tapping empty ground.
        freeze_count = sum(card_count(frame, x) or 1 for x in freezes)
        plan = self._plan(frame, rage_count, freeze_count) or self._fallback_day()
        # **The countdown is not waited out**: a drop during it starts the battle
        # there and then, and the boundary is already drawn. Measured 2026-09-26,
        # a siege machine put down with 8 秒 left had the battle clock at
        # 2分鐘59秒 1.8 s later, and the red line read the same off the
        # last countdown frame as off the first battle frame. Waiting cost the
        # rest of the 30 s every round, 14 s when the plan came back in 12. This
        # used to say nothing could be placed then, from a run with no key.
        battle = self._look("battle")
        # `_flank` lays the troop line on this battle's lattice and hands back
        # the plan to play along it: the plan on the reference camera where the
        # lattice would not fit.
        anchors, plan = self._flank(battle, plan)
        # **Which one-off card holds the siege machine is the plan's own answer,
        # and it used to be arithmetic.** Nothing on the row separates a machine
        # from a hero: neither carries an `xN`, both sit in the same group, and
        # the game draws a health bar over both — measured across a whole
        # recorded run, the 攻城戰車 landed and read as a hero on the next frame.
        # So it used to be settled by counting the plan's heroes against the
        # one-off cards, a bet that came apart whenever the planner miscounted
        # and shifted every hero a slot along with it. A tactic written as steps
        # simply says whether it is sending one.
        row = BattleRow(
            troops=troops,
            machine=singles[:1] if plan.acts("siege") else [],
            heroes=singles[1:] if plan.acts("siege") else singles,
            rages=rages,
            freezes=freezes,
            rage_count=rage_count,
            freeze_count=freeze_count,
            frame=frame,
        )
        logger.info(
            "%d troop card(s), %d machine, %d hero(es), %d spell(s); %d step(s) to play",
            len(row.troops),
            len(row.machine),
            len(row.heroes),
            len(spells),
            len(plan.steps),
        )
        try:
            self._play_tactic(plan, anchors, row)
        except BattleGoneError:
            # The battle wait takes it from here, which leaves through the
            # result screen and empties a card once a battle shows again.
            logger.info("No battle on screen; the rest of the tactic is left unplayed")

    def _play_tactic(
        self, plan: AttackPlan, anchors: tuple[tuple[int, int], ...], row: BattleRow
    ) -> None:
        """Run the tactic straight through, reading once what the game refused.

        **The order is the plan's, and every pause in it is a step.** It used to
        be the loop's: siege, then troops, then heroes, and only once all of
        them were down did anything on a clock get a turn. Two things came out
        of that and neither could be fixed inside it. A spell waited out the
        heroes for no reason a rage recognises — it covers the troops, and they
        are already walking. And the clocks were counted from the loop's own
        idea of when the battle opened, which moves with how long Gemini took to
        answer: measured over 23 recorded rounds the gap those numbers were
        really about, troops down to rage cast, ran from 3.0 to 10.8 seconds
        while the planner asked for the same 14 every time.

        A `wait` counted from the previous move finishing has neither problem,
        and interleaving is then free: troops, a rage, then the rest of the
        heroes is three lines in a list.

        **Nothing is checked between steps, and that is where the time went.**
        Measured on one recorded round, putting the army down took 9.15 seconds
        of which about 1.5 was tapping: six captures at roughly 0.7 s each, plus
        the settles that exist only so those captures have something to see —
        84% of the deployment spent watching itself. A refused drop costs
        nothing to discover late, because the game does not consume the card it
        refused, so the whole tactic goes in blind and one reading afterwards
        says what to send again.

        That reading is taken **inside the tactic's first pause** rather than
        added to it: the pause is the only idle time in a battle, and a check
        that fits inside it is free.
        """
        line = self._line = self._troop_line(anchors, 0)
        steps = merged(plan.steps)
        self._sending, self._unsent, self._onfield = {}, list(row.heroes), []
        self._named, self._spent, self._owed = {}, {}, []
        # How many steps of each act are still to play, so a troop or spell step
        # knows whether a later one of its kind should be left the rest.
        left = Counter(cast_from(step.act) for step in steps)
        opened = done = time.monotonic()
        settled = False
        for step in steps:
            if step.act == "wait":
                # A pause is the only idle time in a battle, so everything that
                # needs a frame is spent inside one: the single reading of what
                # the burst landed, and the check that there is still a battle
                # to play into. Both are free here and neither is free anywhere
                # else, which is why nothing between two taps looks at anything.
                if step.seconds >= CHECK_BUDGET:
                    if self._sending:
                        # A troop card a later step still has a share of is
                        # holding on purpose, so only an emptied row is judged,
                        # and the row still owes its reading until it is.
                        self._settle_drops([] if left["troops"] else row.troops, line, anchors)
                        settled = not left["troops"]
                        line = self._line
                    elif self._battle_ended("playing"):
                        logger.info("The battle ended with %d step(s) still to play", len(steps))
                        return
                    elif not in_battle(self._last):
                        raise BattleGoneError
                if (remaining := done + step.seconds - time.monotonic()) > 0:
                    time.sleep(remaining)
                continue
            self._act(step, row, line, remaining=left[cast_from(step.act)])
            left[cast_from(step.act)] -= 1
            logger.info("Played %s, %.0fs in", step.act, time.monotonic() - opened)
            done = time.monotonic()
        # Whatever the last pause was too short to cover, or a tactic that ended
        # on a drop, still gets its reading.
        #
        # **Troops on their own are enough to earn it**, and this used to ask
        # only about the one-off cards. An army with no siege machine and every
        # hero in the laboratory is all troops, so nothing ever looked at that
        # row after it was poured: a whole row that stayed in its cards went
        # unnoticed, which is the one thing `_spread_troops` exists to answer,
        # and the round was reported without anything having checked whether the
        # army left at all.
        #
        # `settled` is what keeps that from costing every other battle a second
        # capture. The reading is meant to happen once, hidden inside the first
        # pause long enough to cover it, so this only reaches for one where none
        # has happened yet — which is exactly the army that had no one-off card
        # to trigger it.
        if self._sending or (row.troops and not settled):
            self._settle_drops(row.troops, line, anchors)

    def _act(
        self, step: AttackStep, row: BattleRow, line: list[tuple[int, int]], remaining: int = 1
    ) -> None:
        """One step of a tactic, as taps, with nothing read back.

        A step naming a card the row does not carry is skipped rather than
        shifting everything after it: an upgrading hero has no card at all, so a
        plan naming one is an ordinary thing to be handed rather than a fault.

        `remaining` is how many steps of this act are still to play, this one
        included. Before the last, a troop step pours an even share of each card
        and a spell step one bottle per point; the last of each empties the cards.
        """
        points = tuple(plan_point(point, self._panned, self._lattice) for point in step.at)
        middle = line[len(line) // 2]
        # Where a siege machine or a hero goes; see `onto_line`. Said out loud
        # when it moves, since the journal's plan still holds where it was aimed.
        spot = onto_line(points[0], line, self._middle) if points else middle
        if step.act in ("siege", "hero") and points and spot != points[0]:
            logger.info(
                "%s aimed inside the line at %s; dropping at %s", _reads(step), points[0], spot
            )
        if step.act == "siege":
            self._drop_at(row.machine, spot)
        elif step.act == "hero":
            # `who` names the hero for the log and for the prompt to reason
            # with; which card it is comes from the row order, because nothing
            # on the row itself says who is on which card.
            #
            # **`unknown` means every hero still in hand, not the next one.** A
            # tactic that does not know the row — a written plan cannot, since
            # it is written before any army is seen — has no way to name them
            # one at a time, and taking the next card for each such step sent
            # one hero and left the other two in their cards for the whole
            # battle. Measured live on a row of three: `1 of 2 one-off card(s)
            # never landed` where the army carried four.
            wanted = list(self._unsent) if step.who == "unknown" else self._unsent[:1]
            self._drop_at(wanted, spot)
            # Which card each named hero went to, so its own `ability` step can
            # find it again. Nothing on the row says who is on which card, so
            # this record is the only link between the two.
            if step.who != "unknown" and wanted:
                self._named[step.who] = wanted[0]
            del self._unsent[: len(wanted)]
        elif step.act == "ability":
            # **The named hero's card, and only that one.** This used to tap
            # every hero the tactic had out, which fires abilities the plan
            # meant to hold: on `hero queen → hero king → ability queen → wait
            # 20s → ability king`, the king's went at 2 s instead of 22. Live it
            # showed up as 你已經用過這項英雄技能了 on the second step, the
            # game refusing a hero already spent by the first.
            #
            # `unknown` still means all of them, the same rule `hero` follows,
            # because a tactic written before any army was seen cannot name one.
            wanted = [self._named[step.who]] if step.who in self._named else []
            if step.who == "unknown":
                wanted = list(row.heroes)
            # A tap on a card whose hero never landed deploys it instead, with
            # nothing around it, so only what is out gets offered one.
            self._taps([
                (card, CARD_ROW_Y)
                for card in wanted
                if card in self._onfield or card in self._sending
            ])
            # On a drop still unread the tap only selects the card if the game
            # refused it, so the hero stays owed its ability until the reading.
            self._owed += [card for card in wanted if card in self._sending]
        elif step.act == "troops":
            self._pour(row.troops, line, row.frame, remaining)
        elif step.act in SPELL_ACTS:
            cards = row.freezes if step.act == "freeze" else row.rages
            # Bottles, not cards, and the same number the planner was asked to
            # draw points for. Freeze counted its *cards* here, so one card of
            # three bottles kept one of the three points it asked for and
            # `_cast` stacked the whole cargo on it.
            wanted = max(row.freeze_count if step.act == "freeze" else row.rage_count, 1)
            # `spaced` can drop every point it could not clear, which is what
            # the fallback below covers — so `targets` is never empty, `wanted`
            # is at least one, and the slice always carries something.
            targets = tuple(spaced(list(points))) or (middle,)
            if remaining == 1:
                self._cast(cards, targets[:wanted], row.frame)
            else:
                self._cast_some(cards, targets[:wanted], row.frame)

    def _drop_at(self, cards: list[int], spot: tuple[int, int]) -> None:
        """Send every card in one shell round trip, and write down where they went."""
        spot = clear_of_controls(spot)
        if not cards:
            return
        self._taps(
            [tap for card in cards for tap in ((card, CARD_ROW_Y), spot)], gap=SINGLE_DROP_DELAY
        )
        self._sending.update(dict.fromkeys(cards, spot))
        self._sent_at = time.monotonic()

    def _pour(
        self, troops: list[int], line: list[tuple[int, int]], frame: bytes, remaining: int = 1
    ) -> None:
        """Pour every troop card along the line, one card at a time, reading nothing.

        How many taps a card takes is its own `xN` from the opening frame plus
        one for slack, clamped to `CARD_TAPS` — the same arithmetic the
        checked version used, minus the capture between cards. A card the
        artwork swallowed falls back to the ceiling, which is what that constant
        has always been for.

        With `remaining` steps of troops still to play, this one included, a
        card gives this step an even share of what it has left, rounded up, and
        the last step empties it. A card whose count will not read cannot be
        shared, so it waits for the last step.
        """
        for seed, card in enumerate(troops):
            count = card_count(frame, card)
            left = max((count or 0) - self._spent.get(card, 0), 0)
            if remaining > 1:
                taps = min(-(-left // remaining), CARD_TAPS)
                self._spent[card] = self._spent.get(card, 0) + taps
            elif count:
                taps = min(left + 1, CARD_TAPS) if left else 0
            else:
                taps = DROPS_PER_PASS
            if not taps:
                continue
            self._press((card, CARD_ROW_Y))
            self._taps(drop_points(line, seed, taps))

    def _settle_drops(
        self, troops: list[int], line: list[tuple[int, int]], anchors: tuple[tuple[int, int], ...]
    ) -> None:
        """The one reading of the burst: what never left its card, sent again.

        Two questions off one frame, because a decode is the expensive part. A
        one-off card is judged by the health bar the game draws over it, and a
        troop card by whether it has gone grey — the same two readings the
        checked deployment took, once instead of six times.

        A whole row of troops still holding something is the line rather than
        the taps: `_spread_troops` answers that by pushing the flank out, which
        is the backstop that was always underneath the probing.

        **The bars are given `HERO_SETTLE` from the last drop before anything
        reads them.** This used to capture the moment the pause began, which on
        a tactic reading `hero … → wait` is a fraction of a second after the
        hero went down. Measured on the first two rounds of one recorded run,
        both times a hero that had landed — the queen with her cloak already
        running, then the warden mid-landing — carried no bar on that frame and
        one on the next, taken a second later before anything was tapped. The
        retry that followed tapped the warden's card, which spent his tome
        eight seconds in where the plan held it for thirty-five. The wait comes
        out of the pause the reading already sits in.
        """
        time.sleep(max(0.0, self._sent_at + HERO_SETTLE - time.monotonic()))
        after = self._battle_frame("settled")
        spots = dict(self._sending)
        sent = list(spots)
        # Emptied here rather than by the caller, because that is what makes a
        # tactic dropping heroes *after* its first pause work: the check fires
        # whenever anything is waiting on one, so a later drop gets read too. It
        # used to be a one-shot flag, and measured live on a plan reading
        # `hero queen → ability queen → wait 2s → hero king → hero duke`, that
        # check ran while only the machine and the queen had been sent — so the
        # king and the duke went down afterwards and nothing ever looked at them.
        self._sending = {}
        on_field = field_units(after, sent)
        self._onfield += on_field
        self._deployed |= bool(on_field)
        missing = [card for card in sent if card not in on_field]
        holding = list(live_cards(after, troops))
        # A troop row that poured cleanly is the ordinary case and it never
        # reaches `_spread_troops`, which only runs on what is left over — so
        # this is the one place the common deployment is ever watched happening.
        self._deployed |= len(holding) < len(troops)
        logger.info(
            "After the burst: %d of %d one-off card(s) never landed, %d troop card(s) still hold",
            len(missing),
            len(sent),
            len(holding),
        )
        if holding:
            # The cards still to send, and the leftovers the battle poll pours,
            # follow the troops to whichever line ended up taking them.
            line = self._spread_troops(holding, anchors, 0)
            self._line = line
        if missing:
            again, bars = self._drop_singles(
                missing, line, "retry", refused=[spots[card] for card in missing]
            )
            self._onfield += again
            self._deployed |= bool(again)
            # **A hero the retry lands after its `ability` step played gets it
            # now.** That step's tap only selected the refused card: on
            # 2026-12-04 at 15:35 all four heroes were refused, the retry landed
            # them 14 s in, and they fought the whole battle without one. Now
            # rather than later, because the plan's moment has passed and the
            # plans fire an ability with its hero or a few seconds behind; a hero
            # whose step is still to come is in `_onfield` by then and fires at
            # the plan's moment. Only a card under a bar: one the retry found
            # grey already spent its ability, or died.
            if late := [card for card in bars if card in self._owed]:
                self._taps([(card, CARD_ROW_Y) for card in late])
                logger.info("The retry landed %s after their ability step; fired it now", late)

    def _cast(self, cards: list[int], targets: tuple[tuple[int, int], ...], frame: bytes) -> None:
        """Empty every spell card over `targets`, and say so when one would not go.

        One slow selection per card, then that card's placements as a burst,
        since the card stays selected while it still holds something. How many to
        tap comes from the card's own `xN` plus one for slack, falling back to
        the whole target list when the artwork makes the count unreadable.

        A cargo that never leaves the card is the quiet half of the same bug the
        heroes had: nothing downstream notices, and the report says the attack
        went in. So the cards are asked, and the ones still holding something are
        offered the run once more — measured live, a spell placed straight after
        another was the one that got swallowed, so a second selection is usually
        all it wants. They are asked together rather than one at a time, because
        a capture and a settle apiece was most of what a cast cost.

        **A card is finished when it is empty, not when something left it.** That
        distinction used to be missing: the test was whether the `xN` corner had
        repainted, and it repaints on the first bottle to go, so a card that cast
        four of its five read as a success. Measured over three recorded
        battles, the rage card came off the row at x1 on two of them — a whole
        bottle carried home each time, which is the one thing a spell must never
        do. `live_cards` answers the question that was meant all along, since a
        spent card goes fully greyscale and a card with one bottle left does not.
        """
        # A card an earlier step already emptied is not selected again.
        pending = [x for x in cards if not card_count(frame, x) or self._left(frame, x)]
        for _attempt in range(SPELL_ATTEMPTS):
            if not pending:
                return
            # Each card starts where the one before it ran out, so the bottles of
            # several cards cover every point once before any point gets a second.
            start = 0
            for x in pending:
                count = self._left(frame, x)
                cast_count = count + 1 if count else len(targets)
                cells = [targets[(start + i) % len(targets)] for i in range(cast_count)]
                start += count
                self._press((x, CARD_ROW_Y))
                time.sleep(SPELL_SELECT_DELAY)
                self._taps(cells, gap=SPELL_PLACE_GAP)
                logger.info("Spell card at %d held %s, tapped %d", x, count or None, cast_count)
            time.sleep(DROP_SETTLE)
            # One reading for the whole row rather than one per card: `live_cards`
            # decodes the frame it is handed, so asking it per card decodes it
            # per card.
            #
            # **A card that will not empty and a battle that has gone look the
            # same from here**, and the retries used to spend themselves on the
            # second. Measured live on the 探礦者 sheet: the battle had ended,
            # every attempt reported the bottles still in their cards, and each
            # one tapped the panel again. `_battle_frame` asks the question that
            # separates them off the frame already taken, and ends the casting
            # on the second.
            after = self._battle_frame("cast")
            pending = list(live_cards(after, pending))
            if pending:
                logger.info("%d spell card(s) held on to their bottles", len(pending))
        for x in pending:
            logger.warning("The spell card at %d never cast; its bottles stay in it", x)

    def _left(self, frame: bytes, x: int) -> int:
        """What this spell card held at the opening, less what earlier steps cast; 0 if unread."""
        return max((card_count(frame, x) or 0) - self._spent.get(x, 0), 0)

    def _cast_some(
        self, cards: list[int], targets: tuple[tuple[int, int], ...], frame: bytes
    ) -> None:
        """One bottle per target, leaving the rest in the cards for a later step.

        Nothing is read back, because a card still holding bottles is the point
        here; the later step empties the cards and checks they emptied. A card
        whose count will not read is taken to hold enough.
        """
        cells = list(targets)
        for x in cards:
            taps = min(self._left(frame, x) if card_count(frame, x) else len(cells), len(cells))
            if not taps:
                continue
            self._press((x, CARD_ROW_Y))
            time.sleep(SPELL_SELECT_DELAY)
            self._taps(cells[:taps], gap=SPELL_PLACE_GAP)
            self._spent[x] = self._spent.get(x, 0) + taps
            logger.info("Spell card at %d cast %d of its bottles", x, taps)
            del cells[:taps]
            if not cells:
                return

    def _wait_out_battle(self, opening: LootOffer | None) -> bool:
        """Sit through the battle and leave through 回營; False if no loot ever moved.

        `opening` is None for a battle attacked blind (`UNREADABLE_OPPONENTS`),
        whose loot moving is judged from the first reading the battle gave.

        Loot that never drops is how a deployment nothing came of shows up, and
        it costs nothing extra because the panel is already being polled. The
        verdict comes from the last reading anyone took rather than only from
        this loop's own, because remaining loot only ever falls: a battle short
        enough that the first poll ten seconds in already finds the result screen
        is a battle that went *well*, and judging it on nothing was how a village
        taken to 100% got reported as one the army never reached.

        **False is not the alarm on its own; `_seen` is what separates the two.**
        A panel read on every poll and never moving is the deployment that came
        to nothing. A panel that never read at all says only that — measured over
        one twelve-round run, two rounds polled a village whose loot panel would
        not resolve on any frame, and both of them had in fact taken their
        opponent for 800k and 1.1M. Reported as the same thing, the check that
        exists to catch an army that never landed cried wolf on one round in six,
        which is worth less than no check at all.
        """
        deadline = time.monotonic() + BATTLE_TIMEOUT
        first = opening or self._seen
        ended = False
        while time.monotonic() < deadline:
            time.sleep(10)
            # The result screen is the first one with no loot panel on it.
            if ended := self._battle_ended("battle"):
                break
            first = first or self._seen
            # The battle carries on under the dialog with nobody here to see it,
            # and the loot panel read through the dimming, so waiting it out
            # reported a round the player took over as one that took loot.
            refuse_taken(self._last)
            # The button toggles, so it is pressed only while it reads 1x.
            if battle_speed(self._last) == 1:
                logger.info("Playing the last minute at 4x")
                self._press(SPEED_UP)
            self._dump_leftovers()
        if ended:
            self._stars = self._settled_stars()
        self._leave_result()
        return self._seen is not None and self._seen != first

    def _settled_stars(self) -> int | None:
        """The stars the result screen settles on, read before 回營 takes it away; None if it never settles.

        Two frames `STAR_POLL` apart have to agree, since one taken between two
        stars landing shows the first and not yet the second.
        """
        last = None
        for _ in range(STAR_LOOKS):
            stars = battle_stars(self._frame("stars"))
            if stars is not None and stars == last:
                logger.info("The result screen shows %d star(s)", stars)
                return stars
            last = stars
            time.sleep(STAR_POLL)
        logger.warning("The stars on the result screen never settled; this battle's stay unread")
        return None

    def _dump_leftovers(self) -> None:
        """Anything still sitting in a card mid-battle, poured along the line.

        **A card can appear after the army is down.** Measured live: a row of
        eight at the opening had a ninth in colour at 62% destruction, holding
        23, where every original card had greyed out — an event handing out
        troops, and the tactic had no step for it because the planner never saw
        it. Twenty-three troops carried home is worse than any of them landing
        somewhere imperfect.

        So this asks the one question that does not care why: is anything still
        deployable. It costs nothing, because the battle poll was already taking
        this frame to ask whether the result screen is up, and it needs no
        knowledge of whatever event put the card there.

        It is also the honest guard against a plan that simply left something
        out — a `troops` step the planner forgot, or a card the row grew that no
        step names. That was the one part of a free-form tactic worth worrying
        about, and this covers it without validating anything.

        **Spells go out the same way, and are not told apart.** The first
        version skipped the cards it knew were spells, by the x they sat at when
        the row was read — and a card appearing at the front shifts every card
        after it, so those x's point at the wrong ones. Measured live, that let
        a freeze card still holding three bottles read as a leftover. Which is
        the right outcome anyway: a spell nobody cast is a spell carried home,
        so the honest rule is that anything still holding gets emptied, and the
        only thing the distinction ever bought was the selection delay — which
        `_cast` pays for troops too, at 0.6 s once per card.
        """
        if not self._line:
            return
        # The counts here are read off this frame, which already shows what the
        # tactic's earlier steps took; subtracting that again would skip a card.
        self._spent = {}
        # **`card_groups` off a frame that is not a battle invents cards, and
        # this is the caller that then taps them.** Measured live: a battle that
        # had already ended left the shop's 外觀 page on screen, its rows of
        # skins for sale read back as spell cards at x 105 and x 1497 — neither
        # of which is a card position at all — and each was tapped and then
        # poured over twelve points along the drop line, which is what walked
        # the shop from page to page. `Spell card at 105 held None, tapped 12`
        # is the whole record of it. The same shape on another round read three
        # cards off the 探礦者 sheet's row of builder portraits.
        #
        # The frame is already in hand, so asking costs nothing. It is asked
        # here rather than trusted to `battle_over`, which answers only for the
        # result screen and is False for every panel the game puts up.
        if not in_battle(self._last):
            logger.info("No battle on screen; nothing here is a card to empty")
            return
        live = [card for group in card_groups(self._last) for card in group]
        # An `xN` corner is what says a card still holds something to place;
        # heroes and the siege machine carry none, so a hero standing on the
        # field in full colour is not mistaken for a card to empty. These are
        # read off *this* frame, so a shifted row costs nothing here.
        extra = counted_cards(self._last, live)
        if not extra:
            return
        logger.info("%d card(s) still hold something; emptying them", len(extra))
        try:
            self._cast(extra, tuple(self._line), self._last)
        except BattleGoneError:
            logger.info("The battle went while emptying; the cards keep what is left")

    def _fought(self, frame: bytes, opening: LootOffer | None) -> AttackOutcome:
        """Play the battle and say how it went, a takeover or the game leaving the screen included.

        Answered here rather than left to `commands._round`, so the round still
        carries the opponent it fought: `takeover` counts battles by `attacked`.
        """
        try:
            self._deploy(frame)
            return self._outcome(self._wait_out_battle(opening))
        except (SessionTakenError, GameLeftError) as error:
            return STOOD_DOWN[type(error)]

    def _outcome(self, took: bool) -> AttackOutcome:
        """How a battle that was actually fought is reported.

        Four answers rather than two, and the two extra ones are the point: see
        `_wait_out_battle` for why a panel nobody could read is not the same
        thing as an army that never landed, and `_deployed` for why an army that
        landed and took nothing is not that either.

        **Loot that never moved says the attack took nothing; it does not say
        why**, and the difference is where the next person looks. An army that
        never left its cards is this loop's problem — a drop line off the map, a
        camera left somewhere else. An army that went down and came home empty
        is the tactic's, and belongs to `watch-and-fix`. Measured on a live round,
        the loop reported 部隊可能沒有成功部署 for a battle whose result screen
        read 戰敗, 32%, 你獲得了 0: every troop card had drained and three of
        three retried heroes had landed, and the army had simply gone in on the
        side with no storages on it. `_deployed` is what the loop already
        watched happen, so the report can say which of the two it was instead
        of naming the one it did not check.

        **Whether the countdown forced the battle is not one of these**, which
        is why it left this function: it is orthogonal to how the fighting went,
        and `AttackReport.forced` carries it alongside.
        """
        if took:
            return "took_loot"
        if self._seen is None:
            logger.warning("Nothing ever read the loot panel; this round cannot be judged")
            return "loot_unread"
        if self._deployed:
            logger.warning(
                "The army went down and the battle took nothing; the tactic came up short"
            )
            return "no_loot"
        logger.warning("The whole battle passed without any loot moving, and nothing left a card")
        return "nothing_deployed"

    def _find_opponent(self) -> bytes | None:
        """Hold the matchmaker open until a battle opens, restarting it if it drags.

        **The wait is for another live player**, not for a server, which is why
        it can run to minutes and why cancelling is worth doing: a fresh search
        gets a fresh pass over whoever is queueing now. Nothing is lost by it
        either — the builder base charges no search fee, so a cancelled search
        costs only the seconds it ran for.

        The battle is recognised by the card row rather than by the matchmaker
        going away, because the two are not the same moment: the screen fades
        out over the battle it is opening, and a frame caught mid-fade has
        neither on it. **And never on a village**, whose own buttons along the
        bottom read as a card row too: measured on both search restarts logged
        here, a village read as four cards and was deployed into as an opponent.
        """
        for attempt in range(SEARCH_ATTEMPTS):
            if attempt and not self._reopen_search():
                return None
            self._press(NIGHT_FIND)
            opened = time.monotonic()
            deadline = opened + SEARCH_PATIENCE
            while time.monotonic() < deadline:
                time.sleep(SEARCH_POLL)
                if self.should_stop():
                    logger.info("Stop pressed while the matchmaker was still looking")
                    # A battle that opened anyway is played out, as any
                    # committed battle is, and the stop is taken after it.
                    return self._cancel_search()
                png = self._look("searching")
                if _matched(png):
                    logger.info(
                        "Matched after %.0fs on search %d", time.monotonic() - opened, attempt + 1
                    )
                    return png
            logger.info("No opponent in %.0fs; cancelling and searching again", SEARCH_PATIENCE)
            if (png := self._cancel_search()) is not None:
                return png
        logger.warning("Nobody was matched in %d searches", SEARCH_ATTEMPTS)
        return None

    def _cancel_search(self) -> bytes | None:
        """Press 取消, and hand back the battle when a match opened before it landed."""
        self._press(SEARCH_CANCEL)
        time.sleep(2)
        # A match can open in the second before 取消 lands, and then the
        # tap hits the card row rather than the button: that is a battle to
        # play, not a dialog to reopen.
        png = self._look("cancelled")
        if _matched(png):
            logger.info("Matched as the search was being cancelled")
            return png
        return None

    def _reopen_search(self) -> bool:
        """Get back to 開始進攻 after a cancelled search, or say it did not come back.

        取消 drops the game on the village rather than on the dialog, so the
        立即尋找 tap that used to follow it landed on the map and started
        nothing — on both search restarts logged here. A dialog that will not
        come back is a menu this round could not open, which is its own outcome
        rather than a matchmaker that found nobody.
        """
        self._press(HOME_ATTACK)
        time.sleep(2)
        if night_attack_menu(self._look("attack-menu")):
            return True
        logger.warning("The attack dialog did not come back after the search was cancelled")
        self._stuck = "no_attack_menu"
        return False

    def _night_plan(self, frame: bytes) -> NightPlan:
        """The tactic for this opponent: the one handed in, the AI's, or the village's fallback.

        A handed-in plan is played on every stage, since a written tactic cannot
        know which of the two bases it will meet.

        The AI half stays although farming plays a written plan: the user wants
        both villages planned the same way.
        """
        if isinstance(self.plan, NightPlan):
            logger.info("Playing the plan handed in: %s", self.plan.reason or "no reason given")
            self._played = self.plan
            return self.plan
        if self.ai is None:
            self._played = self._fallback_night()
            return self._played
        try:
            plan = self.ai.generate_structured(NIGHT_PROMPT, NightPlan, frame, PLAN_TIMEOUT)
        except Exception:
            logger.warning(
                "Night planning failed; falling back to the configured plan", exc_info=True
            )
            self._played = self._fallback_night()
            return self._played
        self._played = plan
        logger.info(
            "Night plan: from %s, line %s to %s, %d machine point(s), troops %ds behind (%s)",
            plan.deploy_from,
            plan.deploy_start,
            plan.deploy_end,
            len(plan.hero_points),
            plan.troops_after,
            plan.reason,
        )
        return plan

    def _deploy_night(self, frame: bytes, stage: int = 0) -> tuple[list[int], list[int]] | None:
        """Put the whole army down one flank, or None if nothing went down at all.

        The machine cards still alive come back on success — every one of
        them, whether or not the drop read said it landed, because the tap that
        offers an ability is harmless on a card whose unit is not out and the
        read has missed one that was (see the second stage below). That list is
        empty as readily as it is full — a machine the boundary refused is
        still an attack, because the troops went in. **None is the different
        answer**: no card row, no troops on it, or a first stage whose flank
        took neither the machine nor a single troop. Counted as a deployment
        those rounds reported 已進攻並回營 for a battle nothing was played in,
        and `commands.attack` took them for real battles too — toward the
        emulator restart, toward the loot cart, and past the wait between rounds.

        **The second stage opens on a countdown with the surviving machine's
        card preselected**, so `stage` is what says whether to drop it the
        usual way. Measured on four recorded second stages the card comes back
        drawn at the selected width with a white border, and the machine is on
        the field by the time the row is read — the loop's own camera drag
        sends a selected card along the swipe. Dropping it again there was five
        taps on what is by then its ability button, five spots the game
        answered with 請選擇其他兵種, and `field_units` reading a damaged
        health bar — darker green, then yellow to red as the health falls — as
        no bar at all: `never landed`, some fifteen seconds of retries, the
        troops held behind a machine already fighting. And until `card_groups`
        could read a selected card at all, the card was missing from the row on
        every one of those openings, so the machine was offered no ability for
        the whole stage.

        Everything here is the home village's own machinery — the camera, the
        troop line `_flank` lays on the battle's lattice, the passes — with the
        two things the builder base does not have taken out. There are no
        spells to hold back and no ability moment to schedule, so what is left
        after the drops is the clock-free part of an attack: the army goes down
        and the machine is offered its ability until the battle ends.

        Which cards are troops is read rather than positional. The home village
        puts its heroes after the troops and the builder base puts its machine
        first, so a group index would be wrong in one of the two — but the `xN`
        corner means the same thing in both, and only troops carry one.
        """
        zoomed = self._settle_zoom(frame)
        frame = self._settle_camera(zoomed)
        groups = card_groups(frame)
        if not groups:
            logger.warning("No cards found on the battle row; nothing to deploy")
            return None
        slots = [slot for group in groups for slot in group]
        troops = counted_cards(frame, slots, NIGHT_COUNT_WHITE_RATIO)
        # **A machine that died in the stage before cannot be sent out again**,
        # and that is a real state rather than a corner case: the second stage
        # opens with whatever survived, so a machine that tanked the first one
        # is usually gone. Its card stays on the row, greyed, and `_drop_singles`
        # would spend its whole ladder of spots on it — five taps, each with a
        # settle and a capture — before reporting that it took nothing.
        #
        # `live_cards` is what says so, and this is the one thing it measures
        # *well* in this village: a card there greys when the unit it put out
        # dies, which is exactly the question here. It is the same reading that
        # makes it useless for "is this card empty", where what is wanted is
        # whether anything is left to deploy rather than whether it is dead.
        machines = live_cards(frame, [slot for slot in slots if slot not in troops])
        logger.info("%d troop card(s), %d machine card(s) still alive", len(troops), len(machines))
        if not troops:
            logger.warning("Every card on the row reads as a machine; nothing to spread")
            return None
        # Stage 2 opens with a surviving machine preselected, so `_settle_camera`'s
        # drag deploys it before `frame` is captured; `zoomed` is already pinched
        # out after the transition and guaranteed to precede any drop.
        self._keep_screen(frame if stage == 0 else zoomed, "night", stage=stage + 1)
        plan = self._night_plan(frame)
        anchors, _ = self._flank(frame, plan)
        pushed = 0
        # **The machine goes in ahead of the troops, which is the other way
        # round from the home village.** There the siege machine opens the path
        # and the heroes follow the army in; here the machine *is* the army's
        # cover, so it lands first and the troops follow once it has walked far
        # enough to be taking the fire. How long that is comes off the plan
        # rather than out of a constant, for the reason every other clock in
        # this project moved onto one: it is a question about the base in the
        # frame, and only something looking at the base can answer it.
        #
        # Nothing has been dropped before this, so the machine is the first
        # thing the line is tested by — which is what `_drop_singles` is already
        # for: it reads the card afterwards and offers another spot to whatever
        # the game refused.
        line = self._troop_line(anchors, pushed)
        # Skipped outright rather than called with an empty row: `_drop_singles`
        # pays a settle and a capture before it reads what landed, and a stage
        # with no machine to send has nothing for either of them to say. The head
        # start goes with it, because that is the machine's and nobody else's.
        out: list[int] = []
        spots = self._spots(plan.hero_points, machines)
        if machines and stage == 0:
            out, _ = self._drop_singles(machines, line, "machine", spots)
        elif machines:
            # The card comes back preselected, so a tap on the field is what
            # sends it; a tap on the card itself would only deselect it.
            logger.info("The machine came through from the stage before, preselected; sending it")
            self._send_selected(
                machines[0],
                [spots.get(machines[0], line[len(line) // 2]), *single_spots(line, self._middle)],
            )
            out = list(machines)
        if machines:
            # Every live card, not only the ones read as landed: the offer is
            # harmless on a card still holding its unit, and the read misses a
            # machine that is out whenever its health bar is no longer green.
            self._hold(plan.troops_after, machines)
        spread = self._spread_night(troops, anchors, pushed)
        # A machine that went down is an attack even if the troops behind it
        # were refused, so only a round with neither on the field answers None.
        if spread is None and not out:
            return None
        return machines, troops

    def _offer_ability(self, machines: list[int]) -> None:
        """One tap on each machine card, which the game takes if the ability is ready."""
        if machines:
            self._taps([(slot, CARD_ROW_Y) for slot in machines])

    def _hold(self, seconds: int, machines: list[int]) -> None:
        """Wait out the head start the plan gave the machine, using it rather than sleeping.

        The seconds are the plan's; what happens inside them is not a delay of
        this loop's own invention but the same offer `_wait_out_night` makes for
        the rest of the battle. A machine that lands with its ability charged
        should be spending it while it walks.
        """
        if seconds <= 0:
            return
        logger.info("Holding the troops %ds while the machine goes in", seconds)
        self._offer_for(seconds, machines)

    def _offer_for(self, seconds: float, machines: list[int]) -> None:
        """Offer every machine its ability once an `ABILITY_TAP` for this long, blind."""
        for _ in range(max(1, round(seconds / ABILITY_TAP))):
            self._offer_ability(machines)
            time.sleep(ABILITY_TAP)

    def _send_selected(self, card: int, spots: list[tuple[int, int]]) -> bool:
        """Tap the field until a preselected card is no longer selected; True once it went.

        The card's own white border is the verdict, not the health bar: a
        machine carried into the second stage has whatever health it kept, and
        `field_units` reads a bar that is no longer green as no bar at all.
        One blind tap was what a live round paid for — the plan's spot fell
        outside the smaller second base's ground, the game swallowed it, and
        the machine sat selected in its card for the whole stage while every
        ability offer only toggled the selection.
        """
        for spot in spots[:DEPLOY_ATTEMPTS]:
            self._press(spot)
            time.sleep(DROP_SETTLE)
            if card not in selected_cards(self._look("sent"), [card]):
                return True
            logger.info("The preselected machine is still in its card after %s", spot)
        logger.warning("The preselected machine never left its card")
        return False

    def _lanes(
        self, anchors: tuple[tuple[int, int], ...], pushed: int
    ) -> list[list[tuple[int, int]]]:
        """The troops' lines: the tile line alone where the lattice placed it, else the preset flank as a band, each one `PUSH_STEP` further out than the last."""
        if self._tiles is not None:
            return [self._troop_line(anchors, pushed)]
        return [
            deploy_line(LINE_POINTS, *push_line(anchors, pushed + lane, self._middle))
            for lane in range(NIGHT_LANES)
        ]

    def _spread_night(
        self, troops: list[int], anchors: tuple[tuple[int, int], ...], pushed: int
    ) -> list[tuple[int, int]] | None:
        """Empty the troop cards over the troops' lines (`_lanes`); returns the innermost.

        **The preset flank's band is `NIGHT_LANES` lines rather than one**,
        which is the difference between an army in single file and one with a
        footprint — see `night_drops` for the round that measured the file, and
        the constant for why the lanes only ever go outwards. A tile line is
        pushed out a tile at a time and stops on the map's edge.

        **`live_cards` does not hold in the builder base, and that is what this
        exists for.** In the home village a card goes greyscale the moment it is
        empty, which is how `_spread_troops` knows to stop. Here it greys when
        the troops it put out *die*: measured over one recorded attack, all five
        cards read `0x` on the frame after the first pass while every one of
        them was still in colour, and they went grey one at a time over the next
        thirty seconds as the fighting killed them.

        Taken for "still holding something" that cost four more passes tapping
        into empty cards, and worse — each of those passes drained nothing, and
        `_spread_troops` answers a pass that drained nothing by pushing the
        flank further out. So the flank walked 280 px away from a village the
        army had already reached.

        What is used instead is the pass itself, and **whether anything has
        landed yet is what says which of two things a barren pass means.** A
        pass taps `DROPS_PER_PASS` per card against a card holding about four,
        so once one has drained the row empties in that pass and a barren one
        after it is an empty row. Before anything has drained, a barren pass is
        a line the base has grown over, and pushing it out is what the probing
        used to buy without spending three troops to do it.

        Reading the pass *index* instead of that is what an earlier version did,
        and it gave the flank exactly one push: the pass after the pushed one
        has an index of 1, so it read as an empty row and returned with the
        whole army still in its cards. None comes back where nothing ever
        landed, because a round that deployed no troops is not a round that
        fought and `commands.attack` counts it.
        """
        lanes = self._lanes(anchors, pushed)
        shot = self._look("before-pass")
        landed = False
        for index in range(DEPLOY_PASSES):
            for card, slot in enumerate(troops):
                drops = night_drops(lanes, index * len(troops) + card, DROPS_PER_PASS)
                self._taps([(slot, CARD_ROW_Y), *drops])
            time.sleep(DROP_SETTLE)
            before, shot = shot, self._look("pass")
            drained = card_drained(before, shot, troops)
            logger.info("Pass %d drained %d of %d card(s)", index + 1, len(drained), len(troops))
            if drained:
                landed = True
                continue
            if landed or pushed + 1 >= DEPLOY_ATTEMPTS:
                break
            pushed += 1
            logger.info("Nothing has landed yet; flank pushed out to %d", pushed)
            lanes = self._lanes(anchors, pushed)
        if not landed:
            logger.warning("The flank took nothing at any push; the troops stay in their cards")
        return lanes[0] if landed else None

    def _wait_out_night(self, machines: list[int], troops: list[int]) -> None:
        """Sit through the battle, offering every machine its ability every second.

        Blind rather than read, and that is the mode's own shape rather than a
        shortcut: the ability recharges for the whole battle, so there is no
        single moment worth finding and a tap the game is not ready for costs
        one `input` call. A card whose unit never made it onto the field answers
        the same tap by selecting itself, which deploys nothing but does repaint
        its corner, so the stage-end test below sets that aside. Only the
        capture is paced, at `ABILITY_POLL`, because that is what costs.
        """
        deadline = time.monotonic() + BATTLE_TIMEOUT
        shot = self._look("night-battle")
        while time.monotonic() < deadline:
            if battle_over(shot):
                return
            # **A stage can end without a result screen**, and waiting for one
            # cost a whole second stage: the game opened it with a fresh timer
            # and the surviving troops back in their cards, `battle_over` stayed
            # False because a live battle is not a result, and the loop spent
            # four minutes tapping a dead machine's card before timing out.
            #
            # What marks the boundary is the row being repainted — the counts go
            # from the `0x` a spent row shows back to what survived. Measured
            # over the recorded stage-two battle, the corners moved on exactly
            # two frames, once into the second stage and once into the result,
            # against none at all in between; the run without a second stage
            # moved them once. `_next_stage` is what tells the two apart.
            following = self._look("night-battle")
            refuse_taken(following)
            moved = card_drained(shot, following, troops) if troops else []
            # **A card that was selected or let go repaints its corner too**, and
            # the ability taps below move the selection. Measured over one run's 54
            # stage endings, every real one repainted cards whose selection stayed
            # put; the one false ending was a single troop card losing the
            # selection to an ability tap, with the second stage still in its
            # countdown, and the next three rounds met that battle on screen.
            if moved:
                swapped = set(selected_cards(shot, moved)) ^ set(selected_cards(following, moved))
                if swapped:
                    logger.info(
                        "Card(s) %s only changed selection; the stage goes on", sorted(swapped)
                    )
                moved = [card for card in moved if card not in swapped]
            if moved:
                logger.info("The card row was repainted; this stage is over")
                return
            shot = following
            if battle_speed(shot) == 1:
                logger.info("Playing the last minute at 4x")
                self._press(SPEED_UP)
            self._offer_for(ABILITY_POLL, machines)
        logger.warning("The battle never ended; leaving it to the result screen")

    def _next_stage(self) -> bytes | None:
        """Leave the stage that just ended, and say whether the game opened another.

        **Nothing here predicts the second stage.** The game offers it after a
        first attack takes the whole base, sending what survived against the
        opponent's other one, and the condition for that is the sort of rule
        that changes between releases. So this asks the only question that
        cannot go stale: are we back on a village. Anything else with a card row
        on it is another stage to play.
        """
        self._leave_result()
        png = self._look("after-stage")
        if current_world(png) is not None:
            return None
        if card_groups(png):
            logger.info("A second stage opened; the army goes down again")
            return png
        return None

    def _run_night(self, home: bytes | None = None) -> AttackReport:
        """One builder base attack, start to finish.

        No thresholds and no skipping: the matchmaker picks the opponent and
        there is nothing to weigh, because the attack is free and both outcomes
        pay — a win brings home more gold and a loss more elixir. The storage
        limits still apply, against this village's own ceilings; see
        `_stood_down`.
        """
        self._panned = (0, 0)
        self._played = None
        self._holding = None
        home = self._open_attack_menu() if home is None else home
        if home is None:
            logger.warning(
                "The builder base's attack dialog never opened: %s",
                self._stuck or "the game is not on the builder base",
            )
            return AttackReport(world="night", outcome=self._stuck or "no_attack_menu")
        if (full := self._stood_down(home)) is not None:
            return full
        battle = self._find_opponent()
        if battle is None:
            # `_find_opponent` answers None for a stop as readily as for a
            # matchmaker that never matched, and those are not the same news:
            # `takeover` treats a run of `no_opponent` as worth reporting upwards.
            # A dialog that would not reopen after a cancel is a third, and it
            # names itself in `_stuck`.
            if self.should_stop():
                return AttackReport(world="night", outcome="stopped")
            return AttackReport(world="night", outcome=self._stuck or "no_opponent")
        # A match is what pays into the cart, whatever goes down from this
        # side: every attack there is also a defence.
        if self._since_cart is not None:
            self._since_cart += 1
        played = 0
        for stage in range(NIGHT_PHASES):
            # The stages already played count, as `phases` is what `takeover`
            # counts this village's battles by.
            try:
                deployed = self._deploy_night(battle, stage)
                if deployed is None:
                    break
                played += 1
                self._wait_out_night(*deployed)
                following = self._next_stage()
            except (SessionTakenError, GameLeftError) as error:
                return AttackReport(world="night", phases=played, outcome=STOOD_DOWN[type(error)])
            if following is None:
                break
            battle = following
        # `deployed` rather than `took_loot`, because nothing here read any
        # loot: this village pays its elixir into a cart, and the box the home
        # village's panel is read from is battlefield here. What a night round
        # can honestly claim is that troops went out.
        return AttackReport(
            world="night", phases=played, outcome="deployed" if played else "nothing_deployed"
        )

    def run(self) -> AttackReport:
        """One attack on this runner's village, or on the one the game is on when none was named.

        Which of the two rounds to play is only known once a village has been
        read, and opening the attack menu is where that happens first — so a
        runner with none named opens it here and hands the frame on.
        """
        home = None
        if self.world is None:
            home = self._open_attack_menu()
            if home is None:
                logger.warning(
                    "The attack menu did not open: %s", self._stuck or "no village read"
                )
                return AttackReport(world=self.world, outcome=self._stuck or "no_attack_menu")
        if self.world == "night":
            logger.info("Builder base attack run starts")
            return self._run_night(home)
        logger.info("Attack run starts, thresholds=%s", self.thresholds.model_dump())
        return self._run_day(home)

    def _army_short(self) -> bool:
        """Whether the army screen says this round has nothing to attack with.

        **Read twice, because this answer ends the whole series.**
        `split_numbers` cuts a row wherever a glyph misses its template rather
        than dropping it, so one poor leading digit turns `305/305` into
        `(5, 305)` — two numbers, which is exactly what `army_strength`'s own
        `len == 2` guard accepts, and the same shape a real short army has. That
        misread used to cost `IDLE_REST` and now costs the night, so the second
        capture is 0.9 s on a path that was about to walk away anyway, and a
        fault that is real reads the same twice.

        Anything else plays the round — a frame that will not read at all, a
        camp back over the line — because the two mistakes cost very different
        things: a battle fought with too few troops costs nothing, and a night
        stood down for a misread costs every round of it.
        """
        strength = army_strength(self._frame("army"))
        if strength is None or not _too_small(strength):
            return False
        second = army_strength(self._frame("army-again"))
        if second is not None and _too_small(second):
            logger.info("Army is only %d/%d; backing out before the search fee", *second)
            return True
        logger.info(
            "Army first read as %d/%d and then as %s; playing the round",
            *strength,
            f"{second[0]}/{second[1]}" if second else "unreadable",
        )
        return False

    def _next_opponent(
        self, leaving: LootOffer | None
    ) -> tuple[ScoutView | None, bytes] | AttackOutcome:
        """What `_scout` hands back, or how the search ended without an opponent.

        The game leaving is answered here rather than raised, so the round
        still reports the skips whose fees it paid.
        """
        try:
            scouted = self._scout(SEARCH_PATIENCE, leaving=leaving)
        except GameLeftError:
            return "game_left"
        if scouted is None:
            self._give_up_search()
            return "no_opponent"
        return scouted

    def _give_up_search(self) -> bool:
        """Leave a search that ran out of window, by whichever way out its screen has, and say whether the village came back."""
        # An opponent still offering 下一個 has a countdown of its own
        # running, and leaving it to expire is what starts a battle the
        # army sits out. 結束戰鬥 is on that screen for exactly this.
        if self._offered:
            logger.info("Leaving through 結束戰鬥 rather than letting the countdown run")
            return self._end_search()
        # A search with no opponent stays on its screen, which only its 回營
        # leaves; `uncovered` presses it and says whether a village came back.
        if uncovered(self.adb, self.display) is None:
            logger.warning("No village came back after leaving the search")
            return False
        return True

    def _end_search(self) -> bool:
        """Leave an opponent on offer through 結束戰鬥, and say whether the village came back.

        A press that lands while the game is still answering a 下一個 is lost,
        and the opponent that comes up next starts a countdown of its own; see
        `LEAVE_PATIENCE`.
        """
        for _ in range(LEAVE_PRESSES):
            self._tap(END_BATTLE)
            pressed = time.monotonic()
            while time.monotonic() - pressed < LEAVE_PATIENCE:
                time.sleep(1)
                png = self._frame("leave")
                if current_world(png) is not None:
                    return True
                # 下一個 rather than the loot: an opponent whose loot will not
                # read is on offer as much as any, and a battle the countdown
                # started reads its loot too, where this spot is 放棄.
                if time.monotonic() - pressed >= NEXT_SETTLE and skip_offered(png):
                    logger.info("An opponent is still on offer after 結束戰鬥; pressing it again")
                    break
            else:
                if uncovered(self.adb, self.display) is not None:
                    return True
                break
        logger.warning("No village came back after 結束戰鬥")
        return False

    def _run_day(self, home: bytes | None = None) -> AttackReport:
        """One home village attack: scout opponents, weigh their loot, fight one."""
        # The same runner plays round after round, and the loot it last saw is
        # what `_wait_out_battle` judges the battle on. Carried over, a battle
        # short enough that nothing ever read its panel would be judged against
        # the previous opponent's remaining loot and reported as a success.
        self._seen = None
        # Cleared here rather than where the tactic sets it, because `_deploy`
        # returns before the tactic on a battle row it could not read at all —
        # and one runner plays every round of a series, so a flag left standing
        # by the round before would have this one reported as an army that went
        # down, which is the wrong half of the very split it exists to make.
        self._deployed = False
        # A new battle opens on its own camera, so whatever the last one was
        # dragged to has nothing to do with this one.
        self._panned = (0, 0)
        # Both belong to one round's own search, and both are reported on it.
        self._offered = False
        self._swapped = 0
        # And so does the tactic, which the run directory files under this
        # round's own number. Rounds that never reach the planner are ordinary —
        # no opponent above the thresholds, an army under `MIN_ARMY_RATIO`, the
        # attack menu not opening — and carried over, each of them would be
        # filed holding the previous round's plan. That is worse than no file:
        # a `--plan` or fallback series writes identical plans round
        # after round, so nothing downstream can tell a stale copy from a real
        # one. The storages and the stars are this round's for the same reason.
        self._played = None
        self._holding = None
        self._stars = None
        home = self._open_attack_menu() if home is None else home
        if home is None:
            logger.warning(
                "The attack menu did not open: %s",
                self._stuck or "the game is not on the home village",
            )
            return AttackReport(outcome=self._stuck or "no_attack_menu")
        # Before the search fee, like the army check below.
        if (full := self._stood_down(home)) is not None:
            return full
        thresholds = self.thresholds.without_full(self._ceiling, self._holding, self.stop_at)
        logger.info("This round's minimums are %s", thresholds.model_dump())
        self._tap(FIND_MATCH)
        time.sleep(2)
        if self._army_short():
            self.adb.back(self.display)
            return AttackReport(outcome="army_short")
        self._press(ARMY_ATTACK)
        skipped = 0
        self._poor_row = 0
        leaving: LootOffer | None = None
        while True:
            scouted = self._next_opponent(leaving)
            if isinstance(scouted, str):
                return AttackReport(skipped=skipped + self._swapped, outcome=scouted)
            view, frame = scouted
            loot = view.loot if view else LootOffer(gold=0, elixir=0, dark=0)
            forced = view is not None and not view.can_skip
            waived = _waived(view, self._poor_row, thresholds)
            # Leaving is only safe on an opponent that can still be skipped: 結束
            # 戰鬥 is on that screen, and the search fee is already spent, so
            # walking out of 正在搜尋對手 would pay for a battle nothing is
            # deployed in and lose the shield with it. A forced battle is played.
            stopping = self.should_stop() and not forced
            if stopping:
                logger.info("Stop pressed; leaving the search after %d skip(s)", skipped)
            if not stopping and (forced or waived or thresholds.accepts(loot)):
                # `forced` is an inference from an absent 下一個 rather than
                # something the loop can see, and a report carrying only the
                # inference is what let six rounds of one evening read as the
                # game's doing. What separates the two is whether the panel had
                # finished painting, and `_scout` says that where it measured
                # it — restating `can_skip` here would be the same bit twice.
                logger.info("Attacking after %d skips (forced=%s)", skipped, forced)
                outcome = self._fought(frame, loot if view else None)
                return AttackReport(
                    skipped=skipped + self._swapped,
                    attacked=loot,
                    forced=forced,
                    waived=waived,
                    stars=self._stars,
                    outcome=outcome,
                )
            if stopping or skipped >= self.max_skips:
                self._end_search()
                return AttackReport(
                    skipped=skipped + self._swapped,
                    outcome="stopped" if stopping else "all_skipped",
                )
            skipped += 1
            self._poor_row += 1
            self._tap(NEXT_TARGET)
            leaving = loot
