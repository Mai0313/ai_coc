"""Read a scouted opponent's screen: the loot on offer and whether it can be skipped.

The scout screen only stands for 30 seconds before the game forces the battle to
start and takes the 下一個 button away, and every skipped opponent would cost
another call. Position, font and size are fixed by the 1600x900 layout, so the
numbers go through `parsers.glyphs` rather than through Gemini.

What is left here after that engine moved out is this file's real subject: which
of the game's screens is on show, and what the ones a battle passes through are
holding — the loot panel, the army bar, the card row, the storage bars.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal
import logging

from PIL import Image, ImageStat

from ai_coc.models import OreStock, LootOffer, ScoutView, VillageStock
from ai_coc.parsers.frame import open_frame

# The digit reader every number on these screens goes through. It used to live
# in this module, which is why `parsers.home`, `parsers.building` and
# `parsers.hero` each reached in here by private name for it; it has its own
# module now and this file is one of its callers rather than its owner.
from ai_coc.parsers.glyphs import (
    INK_BRIGHTNESS,
    MIN_GLYPH_ROWS,
    MAX_GLYPH_WIDTH,
    _split,
    nearest,
    ink_mask,
    signature,
    row_glyphs,
    glyph_columns,
    split_numbers,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ai_coc.models import World

logger = logging.getLogger(__name__)

# The loot panel sits under the opponent's name, one row per resource. It is
# transparent, so the village behind it shows through to the right of the digits
# and its brighter speckles segment as glyphs of their own. The box cannot simply
# be pulled in tight against the text: loot runs to seven figures, and the widest
# reading measured ran to x 209, so this leaves room for that and no more.
#
# **Since the 2026-10 overhaul the panel sits higher and further left**, under
# the opponent's name and clan: a leading 1 inks from x 86, the icons end by 76,
# and the digits run rows 121-136, 169-182 and 215-229. Swept on two frames of
# one opponent, every box top within 7 px of these read all three numbers, and
# every left edge from 76 to 84; the old left edge cut the leading 1 in half.
PANEL_LEFT, PANEL_RIGHT = 80, 220
ROW_BOUNDS = ((113, 143), (160, 190), (208, 238))
# What is left of the village inside the box is dropped by how badly it matches:
# measured over 21 rows of live frames, all 115 real digits land within 28 bits
# of their template while the blobs read 42 and 57, so the line sits between.
LOOT_DIGIT_TOLERANCE = 35
# The dark row is dimmer than the other two and on the scout screen it peaks at
# 206, where the shared INK_BRIGHTNESS of 200 left almost none of it standing:
# the glyphs came out too short to measure, the row read as nothing, and the
# whole opponent was judged on dark=0.
LOOT_INK_BRIGHTNESS = 190
# **The game dims the whole screen behind a popup**, and the loot panel goes with
# it. Measured on a battle the event's 選擇一項獎勵 cards appeared over: the
# digits peaked at 128 where they read 255 moments later, so a fixed floor of 190
# left zero ink pixels and the panel read as no opponent at all — for the whole
# battle, because the cards stay up until somebody answers them. That is the
# round `_wait_out_battle` then reports as 整場都讀不到戰利品面板.
#
# A lower fixed floor is not the answer: at 110 the *undimmed* village behind the
# panel comes through too, since its own background sits at 107 to 163. What is
# stable across both is the gap between the digits and what they are drawn over,
# so the retry scales its floor to the brightest thing in the row — 128 dimmed,
# 255 not — and asks for 85% of it. Dimmed that puts the line at 109, above the
# 102 background; undimmed it lands at 217, above the 163.
#
# It is a **retry rather than a replacement** so an ordinary frame reads exactly
# as it did: the relative floor only ever runs on a row the fixed one could not
# read.
#
# **What keeps a screen with no opponent from reading as one is the glyph match,
# not this floor**, and it is worth being exact about that because the floor
# offers no margin at all here. 正在搜尋對手 is itself a dim screen — measured on
# the committed frame, its loot box peaks at 102 to 105, so the retry runs on
# every poll of it with a floor of 86 to 89, *lower* than the 109 a genuinely
# dimmed panel gets. It still answers None, on every recorded frame and after
# darkening each scout fixture down to a twentieth of its brightness, because
# whatever ink comes through does not resolve as digits within
# `LOOT_DIGIT_TOLERANCE`. Widening that tolerance would be the change that makes
# this unsafe, not lowering the floor further.
DIM_INK_RATIO = 0.85

# **The double-loot event (2026-11-21) paints the panel in another colour and
# place**: a 可獲得2倍戰利品： line above it, a cupcake and 2倍 after each number,
# the digits a saturated yellow (255, 255, 102) where the ordinary panel's are a
# pale cream (255, 251, 204), and the rows lower, the digits running 120-137,
# 172-189 and 220-238. `ink_mask`'s saturation ceiling drops every yellow digit,
# so only the cupcake's white frosting was left and every opponent read as none;
# the series skipped eleven a round and played nothing.
#
# So a panel that does not read the ordinary way is read again as the event's,
# with its own rows and an ink test cut to that yellow: red and green within
# `DOUBLE_INK_SPREAD` of each other and blue between 30% and 50% of red. Each
# half was needed on the 56 frames of the first event run that showed an
# opponent (12 opponents, every one checked against its image): at the ordinary
# rows the dark row's bottom is cut and a 5 read as 9 (15 824 as 19 824); with
# the ordinary test's spread and no blue band, the event's yellow scenery
# (221, 217, 22) and the cupcake's wrapper (255, 223, 111) fused with the
# elixir row's last three digits and the trim cut 880 984 to 880. Digit pixels
# measured 0.38 to 0.40 blue, with red and green at most 2 apart in the core and
# 19 on the outline, which the floor drops anyway.
DOUBLE_ROW_BOUNDS = ((113, 143), (163, 193), (211, 241))
DOUBLE_INK_SPREAD = 12
DOUBLE_INK_BLUE = (0.30, 0.50)

# How bright the loot panel is once the scout screen has finished fading in. The
# game fades the whole screen up when it puts a new opponent on it, and a frame
# caught in that fade carries the panel and the button at partial opacity —
# **which is a different thing from a panel a popup has dimmed**, the case
# `DIM_INK_RATIO` exists for, because there the numbers are settled underneath
# and here they are still arriving. Scaled to a half-drawn row, that retry
# answers rather than failing, and what it answers is wrong: measured on one
# such frame, elixir came back 4 and dark 62 against the 262 884 and 7 962 the
# same opponent read seconds later.
#
# **The population this has to separate is the frames `read_scout` answers on**,
# and only those, since its one caller asks it about nothing else — a frame that
# answered None takes the same path whatever this says. Among those, over 56
# recorded scout frames and every committed fixture, fading tops out at 191 and
# drawn bottoms out at 227, so the line goes midway across that gap rather than
# beside either edge. The spread is wider than it looks at either end: most
# drawn panels read 247, but `scout_dim_dark` is a dark-themed village at 227,
# and the brightest fading fixture is `scout_faint_panel` at 200, nine below
# this line.
#
# So the margin is 18 either side rather than the 26 a first pass claimed by
# reading the drawn frames as 246 to 247 and missing the dark theme. The panel
# is transparent, so its peak carries some of the village behind it and a theme
# darker than any measured here would read as still fading: that costs the
# opponent, which is skipped and honestly reported, rather than the army the
# other direction costs. A popup over the scout screen rather than over a
# battle is refused for the whole window for the same reason, and is the one
# dim state this treats as always a fade.
PANEL_DRAWN_BRIGHTNESS = 209

# The game paints these buttons in one saturated orange that nothing behind them
# comes close to, so a box around either doubles as a check on which screen is
# up: measured, the button's own screen reads 0.49 and 0.63, every other 0.004.
BUTTON_ORANGE = 0.2
NEXT_BUTTON_BOX = (1380, 595, 1525, 668)
FIND_MATCH_BOX = (150, 635, 400, 695)

# The builder base's own two screens, which have no orange on them at all: its
# 開始進攻 dialog offers 立即尋找 in green, and the matchmaker that opens is a
# near-empty pale field whose only feature is a red 取消.
#
# **The matchmaker is the one that has to be recognised**, because the builder
# base is real-time — it waits for another live player, and measured here that
# took five and a half minutes on one search. A loop that cannot tell that
# screen from a battle spends the wait tapping at it.
#
# The matchmaker takes one box: the red reads 0.87 on it against at most 0.20
# over 4320 recorded home village frames, and the closest of those is the 放棄
# button, which is red and sits in the corner of every battle.
SEARCHING_BOX = (720, 768, 880, 806)
SEARCHING_RED = 0.5

# The home village's search screen, 正在搜尋對手 or the 無法攻擊村莊 notice it
# ends on when no opponent comes, is a grey-blue blur with one beige 回營
# plate in the bottom left, and `back` does nothing on it: a round that gave up
# its search left the game there, and the next pressed `back` for three minutes
# (2026-11-28). The plate's top band, above the portrait, reads 0.605 beige on
# both screens (`search_failed.png`, `searching_home.png`) against at most 0.111
# over 1194 other recorded frames, the committed ones included. The blur to its
# right reads 1.000 on both, and also on the fade into the search where the
# plate has not painted yet, so it only backs the plate up.
SEARCH_PLATE_BOX = (32, 724, 180, 760)
SEARCH_PLATE_BEIGE = 0.4
SEARCH_BLUR_BOX = (220, 730, 600, 870)
SEARCH_BLUR_GREY = 0.8
# Where the 回營 plate is pressed; a tap there took the game home (2026-11-28).
SEARCH_HOME = (105, 800)

# **The dialog takes two**, and the reason is measured: its 立即尋找 reads 0.63
# of button green, and a battlefield read through the same box reads up to 0.69.
# A village is mostly grass, so one green button is not a screen. What no
# battlefield has is the dialog's own cream panel behind it, which fills its box
# outright — and what the matchmaker has instead is that pale field with no green
# button on it at all. Either test alone has false positives across those 4320
# frames; the two together have none.
NIGHT_FIND_BOX = (1100, 570, 1280, 615)
NIGHT_FIND_GREEN = 0.45
NIGHT_PANEL_BOX = (300, 465, 900, 500)
NIGHT_PANEL_PALE = 0.8

# The 聖水車 panel, which is what tapping the builder base's loot cart opens —
# it is not a collect-on-tap marker like the home village's collectors. The
# elixir sits in it until its 收集 is pressed, and the bar beside that button
# says how full it is; measured on the first one this loop opened, 300 000 of a
# 1 000 000 ceiling — and the sheet this commits a frame of writes
# 135 843 / 1 600 000, so that ceiling has grown since.
#
# **The sheet was read off that button's green, and a button the game has greyed
# then read as no sheet at all.** Measured live with both builder base storages
# exactly at capacity, 收集 comes back a flat (178, 178, 178) with 0.0000 of
# button green over a cart holding 135 843 — so the run reported that none of
# its three candidate spots had found the cart, on a frame where the sheet was
# plainly open, and left it covering the village. That is the same shape as the
# hero hall's own lesson: a price is not permission, and the button says which.
#
# So the sheet is recognised by its own furniture — the orange plank the button
# sits on, which is there whatever the button is doing.
#
# **Two boxes, and neither would do on its own.** The plank is wood and a
# village is not short of brown: measured, `shop_skins.png` reads **0.5649** in
# the box above the button — past this threshold — against 0.0000 in the one
# beside the bar, and one recorded home battle reads 0.4141 above against 0.1453
# beside. What the pair buys is the `min`, and that is where the margin is:
# swept over 4 181 recorded frames and all 90 committed ones, the sheet reads
# 1.0000 in both while the highest anything else reaches is 0.1955
# (`hero_hall_menu.png`) among the fixtures and 0.1502 among the recordings.
#
# **Both boxes are held clear of the one thing on this sheet that changes, and
# the first pass was flush against it.** Measured row by row, the plank is wood
# from y 680 to y 717 and the 收集 plate's own dark border starts at 718 with
# its white edge at 720 — and the box's exclusive bottom edge was 718 exactly,
# nought pixels of clearance. **This project has already paid for that**: the
# game draws a lit button taller and bordered, 回營 reads 0.2488 lit against
# 0.3283 plain, and 20 of 21 result screens went unrecognised with the tests
# green throughout because the only committed frame was the plain kind. The only
# frame here is the *grey* kind, so a lit button a dozen pixels taller would
# drag this box under the line and answer "no sheet" on the one state that has
# elixir in it — the bug being fixed, through the other reader. Six pixels of
# margin at each edge, and both boxes still read 1.0000.
CART_PLANK_ABOVE = (1075, 686, 1290, 712)
CART_PLANK_BESIDE = (575, 686, 1020, 704)
CART_PLANK = 0.55
# **A reward chest's room is floored in the same wood**, and the reward it shows
# read as this sheet on both boxes. Its red X, which the room has none of, is
# the third reading: 0.393 of this box on all four sheets, 0.0 on the reward.
CART_X_BOX = (1305, 55, 1372, 122)
CART_X_RED = 0.2
# **The green is the same test and the same number it has always been**, and the
# measurement behind it belongs here rather than in the history: that button
# reads 0.82 of button green over 4 300 recorded frames of both villages where
# nothing else reaches 0.07. What is new is only that this no longer decides
# whether the sheet is up.
CART_COLLECT_BOX = (1110, 740, 1245, 782)
CART_COLLECT_GREEN = 0.4
# What the cart is holding, written `135843 / 1600000` beside that button. The
# left edge is `CART_PLANK_BESIDE`'s own; the right stops 24 px short of the
# 收集 plate, whose border is the ink run at x 1084-1269 in this band and which
# goes white when the game lights the button. The only other ink in the box is
# the drop icon's sheen at x 616-620, five rows tall against a digit's eighteen,
# and **`SPECKLE_ROWS` (8) inside `glyph_columns` is what drops it** rather than
# `MIN_GLYPH_ROWS` — three rows of margin, so a box moved much further left
# would start reading it.
CART_HELD_BOX = (575, 740, 1060, 775)
# **The `/` is not told from a digit by how badly it matches**, which is what
# this line used to be cut at. Measured on the three sheets that read, the `/`
# lands 30 and 38 from its nearest template, and two 1s of `1229712 / 1600000`
# (`night_cart_holding.png`), drawn a pixel over from the rest, land 29 and 31 —
# only two to four bits nearer 1 than 4, so no tolerance takes them in and
# keeps them 1s. At the single line of 24 this used to be, that line came apart
# into three numbers, three looks at the cart would not read, and a builder
# base run ended with the cart holding 1 229 712 of 1 600 000.
#
# The layout separates them instead, with room on both sides. The `/` stands
# 10 to 11 px clear of each neighbour where digits sit 1 to 3 apart, so a gap
# wider than `CART_SPACE` starts a new word. A 1 spans 6 to 7 px where every
# other whole digit spans 12 to 17, so a span no wider than `CART_ONE_WIDTH` is
# a 1. `CART_HELD_TOLERANCE` judges only the other nine digits, which land 6 to
# 19 from their templates. **A digit half covered is not whole**: on
# `night_cart_animating.png` a drop falling across a 0 leaves 9 px of it, which
# this takes for a 1 as the single tolerance did before it (1 at 22). That line
# is refused by its spaces, the drop having opened a gap of 124 across it.
CART_SPACE = 6
CART_ONE_WIDTH = 9
CART_HELD_TOLERANCE = 24

# A troop card keeps its artwork in colour while it still has something to put on
# the field and turns fully greyscale once it is spent. Measured across live
# frames, a spent card reads 0 and a live one 44 or more, which brightness alone
# does not separate at all.
CARD_TOP, CARD_BOTTOM = 760, 860
CARD_HALF_WIDTH = 45
CARD_SPENT_SATURATION = 10

# The row is laid out in groups — troops, siege machine, heroes, spells — and
# the only boundary that has to hold is the first one, because `_deploy` reads
# group 0 as the troops and flattens everything after it (all but a counted
# card ahead of the siege machine and heroes, `day_cards`). Measured, cards sit
# 11 px apart inside a group, and across one the gaps are 34 (troops to siege),
# 16 (siege to heroes) and 25 (heroes to spells) — so the siege machine lands in
# with the heroes, which is exactly what the flattening is for. It only ever
# read as a group of its own while a seam was breaking the card beside it into
# pieces; see `CARD_SPAN`.
CARD_GROUP_GAP = 20
# Cards measure 109-112 px across, though a dark seam over one leaves an 87 px
# piece, so the floor stays low. Once the narrow fragments are gone every real
# card sits at least CARD_EDGE_GAP from its neighbour — which is what exposes
# the row's backing plate where it runs to the screen edge, since that abuts the
# first card instead of keeping a gap.
CARD_MIN_WIDTH = 80
CARD_EDGE_GAP = 5
# What one whole card spans, which is how a card broken in two is put back
# together. The strip is judged on a single averaged row of brightness, so a
# **dark band in a card's own artwork cuts that card in half** — and both halves
# can land under CARD_MIN_WIDTH, at which point the card is gone and nothing
# downstream can tell it was ever there. Measured live on a row of four heroes,
# the third came apart into 46 px and 63 px pieces and was dropped on every
# frame of a five-round run: all five battles reported "3 of 3 hero card(s)
# landed" while that hero sat in a card nothing knew about, and the five run
# afterwards reported 4 of 4. The first hero on the same row was cut the same
# way and survived only by luck, its remaining piece measuring 87.
#
# Two pieces are only joined where their combined span is one card wide, and
# only while neither is already wide enough to be a card on its own. Swept over
# 43 recorded frames a card at rest spans 105 to 112 px and every piece a seam
# leaves is 87 or less, so the floor sits between the two: a card that already
# reads is never joined to the speckle beside it, which on a battle frame is
# what would move its centre off the card and take every reader with it.
#
# The ceiling is that resting width rather than the 118 to 120 a **selected**
# card lights up to, because a card and the 11 px gap to its neighbour come to
# 121 and a ceiling reaching that far would join two cards into one. Nothing is
# selected when `card_groups` runs — `_deploy` reads the row before it taps
# anything — so the wider reading is out of its way.
CARD_SPAN = (100, 116)
# Except that the row is not always unselected when `card_groups` runs. The
# builder base's second stage opens with the surviving machine's card
# **preselected** — 118 px wide with a white border, so that the first tap or
# swipe on the field sends it — and its seam then holds a 1 px sliver of that
# border as well. Read at the resting ceiling the card came apart into 34 and
# 72 px pieces the sliver kept from rejoining, both under CARD_MIN_WIDTH, and
# the machine was gone from the row: `0 machine card(s) still alive` on every
# recorded second stage, so it was offered no ability at all there.
#
# The wider ceiling is allowed only between two white columns, which a
# fragment's own edges never are, and the sliver is always stepped over inside
# such a card. Swept over 2 297 recorded frames that changes exactly the frames
# holding a selected card — 124 with the machine, plus one home-village pass
# whose selected card had been reading 12 px off-centre — and nothing else,
# where the same ceiling for every span invented cards on the attack dialog and
# moved a real one. The border reads 249 to 255 against at most 130 for a
# resting card's edge, so the line sits well clear of both.
CARD_SELECTED_SPAN = 120
CARD_SELECTED_EDGE = 200
CARD_SLIVER = 4
# A resting card's own artwork can leave a sliver too. The home village's
# siege machine with a white `!` painted on its cart reads as 44, 1 and 63 px
# pieces, two 1 px seams either side of a lit column, so the 1 px piece kept
# the other two from rejoining and the machine was gone from the row: `_deploy`
# sent the first hero as the machine and left the real one in its card for the
# whole battle, on 4 of the first 6 rounds of one run.
#
# Outside a selected card a sliver is stepped over only where it sits inside
# the seam, no further than this from the fragment before it. Swept over the
# same 2 550 frames (every one recorded here plus `tests/frames/`), stepping
# over every sliver behind a fragment changed 616 of them: it invented a card
# on 40, mostly the attack dialog, and lost one on 7 mid-battle rows, the
# machine among them where a greyed card joined up beside it. Held to the seam
# it changes 572, and 568 of those gain the machine; the only other change is a
# card moving 5 to 7 px, on rows already part spent mid-battle and on
# `night_village_after_cancel.png`, a village. 1 to 4 px change the same frames,
# so this sits one past the measured seam. Every recorded run swept was the
# home village's; the builder base's rows are only the committed frames.
CARD_SEAM = 2
# **The same cart can break into more than two pieces**, and two at a time never
# put them back: on 2026-10-28 it read as 33, 9, 17 and 45 px pieces, no pair of
# them one card wide, so the machine was gone from the row on all three rounds
# of a run and 大守護者 went down in its place with its ability never fired.
# What keeps one card's pieces apart from the next card's is how dark the seam
# gets: every card is outlined, and on the committed full rows the outline seams
# bottom out at 8 to 35 (38 to 47 on a row still fading in, which `_deploy` never
# reads), while the seams artwork cuts inside a card bottom out at 53 to 60.
# Joined a piece at a time, or across wider gaps, ground speckle on village
# frames ran together into cards that pass the badge test, so a run of pieces is
# put back together only when every seam in it is this narrow and above this
# line, and the whole run is one card wide. Swept over the committed frames and
# three recorded battles, 340 in all: every line from 40 to 53 reads them the
# same, 39 joins speckle on the build panel's frames, 54 changes the attack
# dialog's and 55 loses the machine again; widths of 5 and 6 read them the same,
# and 4 or 7 change rows.
CARD_OUTLINE = 42
CARD_SPLIT = 5
CARD_LIT_BRIGHTNESS = 60
# **Over dark ground the space between two cards goes unlit too**, and then a
# piece off the end of one card and a piece off the start of the next can add up
# to one card wide. The siege machine's cart breaks into 46, 17 and 45 px pieces
# and the first hero beside it into 46 and 63; the 16 px between the two cards
# lights up over bright ground and keeps them apart, but over dark ground the
# cart's last piece and the hero's first were joined into one card at x 620,
# and the pieces either side were dropped as too narrow. The row then read one
# hero short and sent the machine at 620, where it never landed: 57 of 267 home
# rounds over 2026-11-25 to 11-28.
#
# So two pieces stay apart where the gap between them is at least the space
# between two cards, drops to the ground beneath the outline line, and has a
# piece over a third of a card wide on either side. Every join the old reading
# made across a wider seam sits outside one of those: a dark card's lit edges
# measure 23 px or less, and the widest seam inside a card, on the builder
# base's first card, is 10 px at 41 between pieces of 30 and 69
# (`night_countdown.png`). A selected card's seam is wider and darker again, 12
# px at 39 once its sliver is stepped over, with a 34 px piece before it, so a
# selected card is joined whatever these say.
# Swept over 1 238 recorded frames, the 33 rows misread this way are the only
# ones that change; a spacing from 10 to 16, a third from 20 to 45 and an
# outline line from 19 to 52 read them all the same.
CARD_SPACING = 11
CARD_THIRD = 38
# Every real card carries its level in a badge at the bottom-left corner. The
# empty slot the row ends with does not: it is a dashed outline with the
# battlefield showing through, so it segments as a card of its own whenever the
# ground behind it is bright enough, and then arrives downstream as one more
# hero — which cost a run all five of that card's attempts, tapping nothing.
# Measured on a full row, every real card but the one below lights 0.15 of that
# badge or more and the empty slot lights none of it at all.
BADGE_LEFT, BADGE_RIGHT = -44, -4
BADGE_TOP, BADGE_BOTTOM = 838, 874
BADGE_BRIGHTNESS = 175
BADGE_LIT = 0.05
# **The badge is not always gold.** Some cards draw it as a dark plate with the
# level in white, and a level of 1 is one thin stroke that lights 0.0375 to
# 0.0396 of the box above. That is the level-1 card with a crate beside its
# count, which the game puts right after the troops: it was missing from the
# row in three battles of 2026-11-24 and 11-25, and its troops never went down.
#
# So a card also counts as badged where the middle of the plate reads dark and
# grey (brightest channel under 80, channels within 25) with white in it. Either
# alone is not enough: the empty slot over dark ground is all dark, and village
# art reads 0.114 white with no plate behind it. That card reads 0.78 dark and
# 0.107 white here; of the 2 662 spans the badge test above refuses over 1 337
# frames (`tests/frames` and every recorded run), no other reads over 0.35 dark
# with 0.03 white. Only those three rows change, and dark floors from 0.40 to
# 0.75 with white floors from 0.03 to 0.10 change the same three.
BADGE_PLATE_LEFT, BADGE_PLATE_RIGHT = -40, -26
BADGE_PLATE_TOP, BADGE_PLATE_BOTTOM = 852, 872
BADGE_PLATE_DARK = 0.55
BADGE_PLATE_INK = 0.05

# Troop and spell cards carry an `xN` count in their top-right corner; hero and
# siege cards do not. Reading the number itself is not reliable — on a card over
# a pale illustration the count merges into the artwork — but its presence is.
#
# **What is white here is the count's own text, and a hero's artwork can be
# white too.** The ratio was 0.10, drawn between a counted card's 0.21 and the
# 0.03 an uncounted one read on the frames available then. 飛龍公爵's card
# breaks that upper figure on its own: its horns and teeth land squarely in this
# box and read 0.1386 — measured on `battle_in_progress.png` and again live on a
# battle where the loop then poured four rounds of twelve taps into that hero
# card, 56 seconds of a battle that had already deployed everything.
#
# The floor is the faintest home village count on a committed frame, 0.2067
# (`cards_partly_spent.png`, slot 413). The line was drawn at 0.16 while the
# builder base still read its cards against it and `night_stage2_cards.png`
# went down to 0.1835; that village now has a line of its own below, so the
# home line has room on its upper side, and the reading it refuses is a hero's
# face.
COUNT_TOP, COUNT_BOTTOM = 748, 772
COUNT_LEFT, COUNT_RIGHT = 6, 58
COUNT_WHITE_RATIO = 0.16
# **The builder base draws its counts in a smaller hand, and has no hero to
# mistake for one**, so it gets a line of its own. Measured 2026-10-08 on one
# night's run, a `1x` reads 0.1474 every time, under the home line, and every
# such card was taken for a machine: 30 of them across 14 second stages, never
# spread and tapped once a second for an ability, which moved the selection
# and once ended a stage still in its countdown (#368). A selected troop card
# reads lower again, 0.0857 to 0.1290 over that run and the next, and the
# machines, selected or not, read 0 to 0.0353 on every committed frame; this
# sits midway between the two.
NIGHT_COUNT_WHITE_RATIO = 0.06
# The count's ink needs a higher floor than the loot panel: the card art is
# brighter than a village. `x` leads every count and is 16 px wide, or wider
# where a pale illustration runs into it, so `card_count` takes a glyph that
# matches no digit as the `x` from this width up.
COUNT_INK_BRIGHTNESS = 225
COUNT_X_MIN = 13
# A real count's digits sit at 18 and 9 bits off their templates over this
# artwork while the scraps of it that survive read 31, so the line goes between.
COUNT_DIGIT_TOLERANCE = 30
# Where `card_count` starts reading, left of the card's slot. The count is
# right-aligned, its last digit ending 46 or 47 px right of the slot, so its `x`
# moves left as digits are added: 14 to 21 px right of the slot at one digit, 4
# at x12 and 8 px left of it at x44, where reading from `COUNT_LEFT` cut the `x`
# off and took the first 4 for it (x44 read 4, 2026-12-01). 24 leaves room for
# a third digit.
COUNT_READ_LEFT = -24
# Nothing of the count starts this far right of the slot: a scrap of card art
# there is what made a pale x12 read 121 (a four-pixel sliver at 48).
COUNT_END = 47

# Freeze is the one spell CoC draws in cyan. Measured over the recorded rows, a
# freeze card's lower half reads (141, 224, 242) against rage's (163, 137, 201),
# and every other card that reaches this test sits at 145 of green or below.
#
# Cyan is high green **and** high blue, and only the green half of that used to
# be asked. What the missing half lets through is a spell that is merely green,
# and heal is one: its bottle is green with none of the blue, so it would read
# as freeze and be held back for the defences when what it is for is the troops
# — where a spell this call does not claim already goes. Measured, blue runs 242
# on freeze against at most 201 on everything else, so the line sits between.
# Heal itself has not been measured here, because this village has never flown
# one; the blue floor comes from what cyan is rather than from a sample of it,
# which is why it is set off freeze's own margin and not off a guess at heal's.
SPELL_ART_TOP, SPELL_ART_BOTTOM = 790, 860
SPELL_ART_HALF_WIDTH = 40
FREEZE_GREEN = 190
FREEZE_BLUE = 220

# `305/305` on the 我的軍隊 screen, which is the last point before the search fee
# is charged. The troop icon before it and the slash between the two numbers are
# not digits, and that is exactly how they are found: every real digit matches a
# template within ARMY_DIGIT_TOLERANCE (measured 12-18) while the slash reads 25
# and the icon 74, so anything over the line splits one number from the next.
ARMY_BOX = (700, 192, 880, 230)
ARMY_INK_BRIGHTNESS = 200
ARMY_DIGIT_TOLERANCE = 22

# What a drop that landed leaves behind, which is the only evidence the game
# gives that can be trusted. A counted card repaints its `xN` corner, and it does
# so even where the number itself will not read: measured live, a corner whose
# card lost something differs in 368 to 1139 of its pixels, and one whose card
# did not differs in exactly none. Selecting a card was among those once, but a
# builder base troop card losing the selection moved 598 on 2026-10-08, inside
# that range, so whoever compares corners across a selection change has to set
# it aside (`_wait_out_night` does).
#
# The red banner used to stand in for this and cannot. Measured live, a troop
# tapped inside the boundary is as often swallowed in silence as it is answered
# with 你無法在紅線區域內派遣部隊, while 請選擇其他兵種, 已部署所有兵力 and 該法術
# 已用完 are the same red in the same place — and so is a burning building, which
# put four flanks in a row through a push they never needed.
CARD_CORNER_INK = 40
CARD_CORNER_PIXELS = 20

# A hero's card does not empty when the hero lands: it turns into the ability
# button and keeps its colour, so `live_cards` cannot tell one that went down
# from one still waiting. The health bar the game draws over the card can —
# measured, it fills 0.33 to 0.37 of this strip while a hero still in the card
# leaves at most 0.02. It takes a second or so to appear, so read it after a wait.
#
# The bar sits above the card row, which means the battlefield shows through this
# strip until the bar is drawn, and grass is green too. A brightness-and-hue test
# read that as a bar — a hero reported as landed while it sits in its card, which
# is the exact failure this reader exists to catch. Swept over 126 recorded
# frames taken before anything had been deployed, across eleven battles and their
# themes, it called a hero landed on 52 of them; this test calls none.
#
# Blue is what separates them: measured over the two, the bar runs (101, 231, 9)
# and grass (131, 184, 53), so the bar is both greener and has almost no blue in
# it at all where grass keeps a third of a channel.
#
# Known and left: the bar brightens for a moment when an ability fires. Measured
# 2026-09-27 on one recorded frame, a queen whose cloak had just gone off drew
# her bar at (150, 255, 45) to (96, 238, 36), over the blue line, and read as no
# bar; the next frame read (101, 231, 9). By then the ability is spent, so the
# retry that follows only gets 你已經用過這項英雄技能了, while loosening the line
# risks the grass it exists to keep out.
HERO_BAR_TOP, HERO_BAR_BOTTOM = 714, 738
HERO_BAR_HALF_WIDTH = 50
HERO_BAR_GREEN = 0.15
HERO_BAR_MIN_GREEN = 200
HERO_BAR_MAX_BLUE = 30

# The village's own storages, on the four bars down the home screen's right edge.
# Only the first three are read; the fourth is gems. The numbers are right-aligned
# against the icons, so the box reaches far enough left for eight digits and their
# separators, which is more than any storage holds.
#
# The tolerance was 22 on the reasoning that a real digit here matches within 11,
# and that turned out to be a measurement of one village rather than of the font:
# a gold row reading 10 649 867 matched every glyph but its 9, which came in at
# 25 and failed the whole row. It failed it on every frame, because the number
# does not change between them — so this was not a flicker to be retried, it was
# a village whose storages simply could not be read, and the farming loop
# treats that as "not now": it stops watching for a full storage.
#
# Swept over 48 live village frames the worst real glyph is that 25 and the rest
# sit at 15 or below, so the line goes above it. What the tolerance is not
# holding back is the other screens: measured over 18 frames of loading screens,
# the army screen and spend dialogs, not one produces a single glyph in any of
# these three boxes, so a screen that is not the home village reads as no screen
# whatever this is set to.
#
# The bars carry a gloss of their own along the top of the filled part, and it
# reaches into the row above the digits. Under the shared ink test it survives as
# a four-row blob, which is far too short to be a digit and would be thrown away
# for it — except that a blob landing in the gap between two digits joins them
# into one span too wide to be a glyph and too poor a match to be cut, and the
# whole row fails. Measured live on a village holding 130 480 dark, the gloss
# bridged the 1 and the 3 on every frame; every cut of that 24 px span left one
# half 33 bits or worse off its template, so the row read as nothing and `_home`
# spent five rounds pressing `back` at a village that was already up.
#
# The gloss is blue-grey, (143, 180, 203) give or take, where a digit is white —
# so what separates them is saturation rather than brightness, which the gloss
# clears by a handful of levels. Measured, the gloss reads 56 to 62 while all
# three rows of six recorded villages read the same number at every ceiling from
# 20 to 55, so the line went between with room on both sides. The bars' digits
# have since moved to `STOCK_BAR_SATURATION`, lower still, because a village
# showing through a bar reads 20 to 29; this one now holds the cart's held line
# and the capacity tooltip, whose digits are painted the same way. The loot
# panel and the army screen are painted over other things and keep the shared
# ceiling.
STOCK_LEFT, STOCK_RIGHT = 1300, 1523
# **The dark row gets its own left edge, because its number is shorter.** Gold
# and elixir cap at 24M and their eight figures reach back to about x 1338; dark
# caps at 370 000, so six figures put its leftmost digit at 1356 across every
# one of 107 recorded readings. That difference is the only room there is, and
# it is needed: measured live, a collector's own full marker floated behind this
# row and laid ink from 1300 to 1338, which failed the row — and `read_stock`
# failing is how `_home` decides it is not on the home village, so `walls`,
# `collect` and the attack loop all stood down together on a village plainly on
# screen, each reporting it could not get back to one.
#
# 1348 sits ten pixels clear of that marker and eight clear of the digits. The
# same edge **cannot** be given to the other two rows: tried, and a village
# holding 14 000 000 gold read back 4 000 000, the leading digit cut off.
#
# A gap threshold does not separate the marker from the row, because a real
# number carries gaps of up to 85 px between its digit groups, wider than the
# 41 px that separated this marker from its row.
#
# **This edge is no longer the only thing holding the row up**, and it is kept
# because it is free rather than because it is sufficient. `_read_row` drops the
# village off the left end now, which is what this comment used to say could not
# be done: the reading it named as the cost — a map-corner frame whose dark row
# led with a glyph 66 off its template — turns out to be village bleed and not a
# digit at all, because `world_day.png` is the same village away from the corner
# and reads back the same 311 298 without it. What forced the question is that
# the camera is now parked in that corner on purpose, so a bar this edge does not
# happen to clear stopped reading on every frame rather than on some.
STOCK_DARK_LEFT = 1348
# **Where the bars are since the 2026-10 overhaul**: their digits ink rows 37-55,
# 99-117 and 161-179 and end at x 1518, with the icons from about 1530. The
# boxes and the right edge were swept over every frame recorded that day, and
# every box from 2 px tighter to 2 px looser read the same, as did every right
# edge from 1519 to 1527; at 1531 the icons join the last digit.
STOCK_ROW_BOUNDS = ((27, 66), (89, 128), (151, 190))
STOCK_DIGIT_TOLERANCE = 30
# **A row that needed the village trimmed off it has to read cleanly to be
# believed**, which is a tighter bar than the one a row that read straight off
# clears. Dropping the leading glyph is also dropping the rule that made
# `STOCK_DIGIT_TOLERANCE` safe on screens that are not the home village — any
# poor glyph failed the row — so something has to take that job back for the
# rows this trims. Measured over every recorded frame, the rows where the trim
# is real read a worst glyph of 7, 7 and 11, while the five where it is a
# battle screen's own white text (the attacker's name, whose wide first letter
# trims as village) all read exactly 30. The line goes in that gap.
#
# It can only ever hand a trimmed row back the answer it had before any of this
# existed, which is None, so nothing that reads today can be reached from here.
STOCK_TRIMMED_TOLERANCE = 20
# **The leftmost glyph has to match more closely than the rest to count as a
# digit**, because it is the one the village can fake. A collector's bubble left
# of the elixir bar read as a leading `1` at 28, inside `STOCK_DIGIT_TOLERANCE`,
# and 11 778 462 came back as 111 778 462 (`stock_bubbles_left_of_elixir.png`).
# Measured over every fixture that reads a village, a glyph the village put there
# sits at 28 at best, so the line goes below that. **Since the 2026-10 overhaul
# a real leading `3` reads 22 to 24**, so the old line of 23 trimmed 3 361 479
# to 61 479 on a live builder base, which the loop logged as the cart paying
# -2 746 000. Swept over every committed frame and the 2 300 recorded on
# 2026-10-13, no other real leading digit passed 22. On a village frame nothing
# else came under 51; off one, a 0 on the attack menu read 28. The builder base's gems bar leads its dark row with a
# green `+` at 30, which this trims too: that row now reads the gem count itself
# instead of it with a 4 in front, and nothing compares it.
STOCK_LEADING_TOLERANCE = 26
STOCK_INK_SATURATION = 45
# **The bars' own digits take a tighter ceiling still, because what the village
# shows through them is pale rather than bright.** A collector marker's cream
# plate seen through a bar's translucent end reads 20 to 29 here, under the
# ceiling above, so it joined the leading digit: one park read 4 317 549 as
# 317 549, another 8 780 030 as 780 030, and a third took a scrap of plate for a
# leading 1 and read 14 317 549. The digits themselves sit at 0 to 14 bar a few
# edge pixels. At 14 all four read right, two committed frames that read None
# for the same reason read their numbers, and every other committed frame reads
# what it read before. The cart's sheet and the capacity tooltip keep the
# ceiling above: at 14 the cart's 1 600 000 read 1 600 008.
STOCK_BAR_SATURATION = 14
# **And a digit's own white is purer than anything showing through the bar.** A
# pink-white decoration behind the dark bar's empty end, reading up to 225 and
# 4 to 7 in saturation, filled the gap of 114 647 and fused 4 and 6 into one span,
# so the whole frame read None and a farming run stalled on its baseline. No
# ceiling on saturation reaches it, and a brightness floor only clears it with
# no room: 215 left it in, 225 took it out, and 230 already read a tooltip frame
# as a village. What does separate them is shape: a digit's core is 253 to 255
# and its anti-aliased edge touches that core, while what shows through rarely
# reaches either. So a bar's ink also has to be, or touch, a pixel brighter than
# this. Swept over every committed frame and 1 708 recorded ones, any core from
# 240 to 250 and a reach of one or two pixels read the same: eight frames that
# read None read their numbers, checked by eye, and nothing else changed.
STOCK_BAR_CORE = 245
# **The gems bar**, the home village's fourth and the builder base's third (where
# `read_stock` takes it for dark elixir), is drawn like the storages: digits
# right-aligned against the gem, the village showing through on the left. The left
# edge clears the green + that buys gems (1325 to 1369). Swept on 2026-11-12 over
# every committed and recorded frame: the 16 whose storages read all read their
# gems right (2 227 to 5 708, checked by eye), and every left edge from 1362 to 1410
# read the same. A storage tooltip left open draws its own white figures across this
# row (寶庫中 ： 0 read as 0 over a dimmed 5 708 on `hud_tip_day_elixir.png`) while
# `current_world` still names the village, so it is read only off a frame whose
# storages read, which the tooltip prevents (`ScreenRunner.read_storages`).
GEMS_LEFT = 1372
GEMS_ROWS: dict[World, tuple[int, int]] = {"day": (213, 252), "night": STOCK_ROW_BOUNDS[2]}

# 最大儲存量 on the tooltip a tapped storage bar drops open, which is the one
# place the game writes down how much that storage holds. The panel hangs under
# the bar that opened it, its first line 59 to 65 px below that bar's digits —
# not one pitch, so each row has its own box, measured on 2026-10-13 on both
# villages and swept: each box sits midway in the range of tops that reads the
# line whole without reaching the line under it.
#
# The line reads 最大儲存量 ： 24 000 000, and what makes it readable is that
# the label is not a number: every real digit lands within 4 bits of its
# template while the Chinese and the colon read 46 and up, so `split_numbers`
# cuts the line at the label and the capacity is the last number left.
#
# **The panel is translucent, and its first line sits exactly over the next
# bar's digits**, which is what sets `CAPACITY_TOLERANCE` from below: on a full
# home village the dark bar's 470 000 sat behind the elixir line and pushed the
# 7 of 27 000 000 to 16 bits; at 15 the line was cut into 2 and 000000, the
# elixir ceiling read 0, and a ceiling of 0 drops that storage out of
# `StorageCapacity.full`. From above it is 30: a scrap at the right end of the
# box, which at 30 joins the line as one more 0 and reads 2 450 000 as
# 24 500 000. The line goes midway.
#
# **And with no tooltip open the same box reads the next bar**, which would hand
# the elixir held back as the gold ceiling. So the tooltip is confirmed first by
# its top edge, a white line 1 px tall across the panel at `CAPACITY_EDGES`
# (0.77 of the span on every tooltip, at most 0.51 on anything else drawn
# there), with the panel's dark under it, which is what a page of white like
# the shop's does not have.
CAPACITY_ROWS = ((92, 121), (158, 187), (220, 249))
CAPACITY_X = (1340, 1590)
CAPACITY_TOLERANCE = 23
CAPACITY_EDGES = (76, 142, 204)
CAPACITY_EDGE_SPAN = (1390, 1560)
CAPACITY_EDGE_WHITE = 0.65
CAPACITY_EDGE_REACH = 2
CAPACITY_UNDER = 4
CAPACITY_UNDER_WHITE = 0.3
# The home village's tooltip since game version 19.32.4 (2026-11-16); the
# builder base still draws the one above. It is an opaque pale panel of three
# lines, 最大儲存量 first, in white digits with a dark outline, so the ink is
# what is brighter than the panel and nothing shows through. Measured on one
# tooltip per row: the panel's top is at `PALE_TOPS`, its first line reads whole
# from any box top 4 px above that to 13 below (`PALE_ROWS` sits midway), and
# the dark row's panel hangs 58 px further right than the other two
# (x 1145 to 1572 against 1087 to 1513), which `PALE_X` follows.
#
# It is confirmed by its top edge as the other is: the panel's flat colour
# across `PALE_SPAN` just under the edge and not just over it, which is what
# keeps the second line of the tooltip above from reading as this row's own
# (`PALE_SHARES` has the measurements).
PALE_ROWS = ((76, 105), (137, 166), (199, 228))
PALE_X = ((1250, 1510), (1250, 1510), (1310, 1568))
PALE_TOPS = (71, 132, 194)
PALE_SPAN = (1160, 1500)
PALE_PANEL = (208, 204, 192)
PALE_REACH = 10
PALE_INSIDE = 4
PALE_OUTSIDE = 5
PALE_SHARES = (0.9, 0.3)
PALE_INK_BRIGHTNESS = 232

# The 回營 button on the battle result screen. It is the one screen a farming
# loop reliably ends on and the one it could not get off: the button only comes
# alive once the stars have finished flying in, so the single tap fired the
# moment the loot panel disappeared landed on nothing, and four runs in a row
# then found the village covered and stood down without attacking. Measured, the
# button fills 0.33 of this box in green against at most 0.05 of any other
# screen, the attack menu's own buttons included.
#
# **Except one, and it cost a farming run 40 minutes.** The game's event
# reward screens — 周期挑戰獎勵之路已完成 and its like — are pages of green
# tick marks, and one of them lands squarely in this box: measured, 0.2009,
# comfortably over the old 0.15 threshold. That screen closes on a red X in its
# own corner and answers nothing at all at 回營's position, so a loop reading it
# as a result screen taps a spot with no button on it for as long as it is
# allowed to. Measured live, 18 rounds of it, every one reporting
# 畫面不在建築大師基地 while a battle it had already matched into ran out
# underneath. So the line goes above that 0.2009, and `_leave_result` presses
# `back` when the tapping does not work, which is what gets out of the ones this
# reader has never seen.
#
# **The game draws this button two ways, and only one of them was ever
# measured.** The 0.3283 that set the old 0.25 is `battle_result.png`, a plain
# green plate. The live game also draws it lit — a white border and a washed-out
# fill, which is the same button offered as the primary action — and that reads
# **0.2488**, just under the line. Swept over every recorded frame of a day of
# farming, 20 of 21 result screens were the lit kind and not one cleared 0.25,
# so `battle_over` was answering False on the real thing: `_wait_out_battle`
# spent its whole `BATTLE_TIMEOUT` on every round, and `_leave_result` returned
# without ever tapping 回營. Four minutes a round, and the loop limped home on
# `_home`'s `back` instead. The tests passed throughout, because the only
# fixture was the plain kind — which is why `battle_result_lit.png` is committed
# beside it now.
#
# The same sweep is what sizes the new line: every frame that is not a result
# screen reads at most 0.2057 (a mid-deployment capture), so 0.23 sits between
# that and the lit button's 0.2488 with the plain one far above both.
RETURN_HOME_BOX = (690, 738, 910, 796)
RETURN_HOME_GREEN = 0.23

# The three stars across the top of the home village's result screen, one box
# inside each slot's body, the middle one above its 摧毀率 text. A slot not won
# is a dark translucent star over the dimmed village; a won one is silver, not
# the gold it is easy to expect. Measured on a 100% battle's result
# (`battle_result_three_stars.png`) and its animation, a 57% one's
# (`battle_result_two_stars.png`), a 74% one's (`battle_result_one_star.png`)
# and `battle_result_lit.png` (0 stars, 49%), every frame of five live
# result screens included: every won slot 0.997 to 1.000 silver, every other
# 0.000, with mean brightness 43.0 to 87.3 on a slot not won and 0.0 on
# `battle_result.png`, caught before any star was drawn.
STAR_BOXES = ((620, 160, 680, 220), (785, 60, 815, 100), (920, 160, 980, 220))
STAR_DRAWN = 25
STAR_SILVER_FLOOR = 150
STAR_SILVER_SPREAD = 45
STAR_SILVER = 0.5
# **`battle_over` alone answers on more than the result screen**: the Helper
# Hut's dialog, the Prospector's, a reward chest and the builder base menu all
# pass it, and their slots read as no stars won. So the gold ribbon the stars
# stand on has to be there too, read off both its ends: 0.825 to 0.839 gold on
# every result frame of both recordings, against at most 0.000 at one end or
# the other on every other frame `battle_over` takes (the helper dialog reads
# 0.728 at the left). A star still landing covers the right end (0.274), which
# only leaves that frame unread.
STAR_RIBBON_BOXES = ((460, 200, 580, 280), (1020, 200, 1140, 280))
STAR_RIBBON_GOLD = 0.5

# The 放棄 plate, which is what says a battle is still being fought. **A card row
# is not that, and reading it as one is what left a loop tapping inside the
# shop.** `card_groups` segments a band across the bottom of the frame into
# card-shaped bright patches, so anything with a row of portraits or tiles there
# answers it: measured, the 探礦者 panel reads three cards off its builder
# portraits and the shop's 外觀 page reads a row off the skins it is selling.
# Both were then taken for battles — the loop kept casting into them, and
# `uncovered` refused to press `back` at what it thought was a battle, which is
# a deadlock rather than a wasted round. One incident held a run for ten minutes
# across ten rounds; another spent twenty frames browsing hero skins at $330.
#
# **The box is where the two villages overlap, not where either button is.** The
# home village draws 放棄 at about y 645-690 and the builder base draws 結束戰鬥
# higher, at about y 600-655, so a box cut to the home village's own button
# reads the builder base at 0.2690 — and this is asked in both worlds, so a line
# drawn above that would press `back` at a builder base battle, which is the one
# thing the filter exists to prevent. The 24 px both buttons cross reads 0.6065
# to 0.6153 over every recorded home battle and 0.7539 on the builder base
# fixture, against 0.0000 for the two panels this fixes.
#
# Swept over every recorded frame this is ever asked about — `current_world`
# naming no village, no result screen up — a battle never reads under 0.6065 and
# the panels never read over 0.0000. The line goes at 0.45, which is a fifth of
# the way down from the lowest battle and nowhere near anything else.
#
# A scout screen is the one thing that lands on both sides: its own 結束戰鬥 sits
# where 放棄 does, so an opponent on offer reads 0.6065 like a battle while
# 正在搜尋對手 reads nothing at all. Both answers are safe — the first leaves a
# scout screen alone, which is what `_scout` wants, and the second presses
# `back` at a search that has nothing to lose.
#
# **The builder base draws no plate at all until its countdown ends**, which is
# the one place this reads False over a live battle: measured across a recorded
# builder base round, the 40 s of 離戰鬥開始剩下 read 0.0000 with a full card row
# and the fighting that followed read 0.7539 to 0.7715 on every frame. That
# window was measured rather than reasoned about, by pressing `back` in it on
# the live game: it raises 確認退出遊戲, the same dialog a clear village raises,
# not a surrender — and the countdown carried on underneath. `uncovered` only
# ever presses `back` and never answers a dialog, so the worst it costs there is
# the None it already returned before any of this.
ABANDON_BOX = (20, 636, 200, 660)
ABANDON_RED = 0.45

# The speed button the game puts up on the right of a battle once a minute is
# left, labelled 1x or 4x; a tap toggles between the two. Measured live over
# two recorded home battles: it first showed at 1分鐘 0秒 (1分鐘 2秒 had none) and
# stayed until the result screen, and three taps in a row read 4x, 1x, 4x. A
# builder base stage draws the same button in the same place at its own 59秒,
# reading the same 0.485 and 621 below, with nothing deployed at all.
#
# The plate reads 0.471 to 0.485 green with either label, against at most
# 0.075 at this spot on 509 recorded frames without it. **Grass passes the same
# green test**, so position alone keeps it out: the box slid over the field of
# 302 recorded battles finds 1.9 million windows at 0.3 or more. None of them
# holds more than 404 px of white ink, while the label is drawn pixel for pixel
# the same each time at 621 px for 1x and 865 px for 4x. So the ink has to be
# there too, and it is also what tells the two labels apart, each line sitting
# between the readings either side of it.
SPEED_BOX = (1488, 462, 1580, 560)
SPEED_GREEN = 0.3
SPEED_INK_BRIGHTNESS = 230
SPEED_LABEL_INK = 500
SPEED_FAST_INK = 740

# 還在嗎 / 你因閒置過久而中斷連線. A loop that leaves the game sitting between
# rounds will meet this, and nothing else clears it: the game stops responding to taps
# until 重新登入遊戲 is pressed. Measured, its flat grey panel fills 0.97 of this
# box where a village reads 0.14 and even the result screen only 0.45.
#
# 連線已中斷 / 與伺服器連線中斷 is the same sheet with 再試一次 where the button
# was, and it reads here too — measured at 0.94 dark and 1.00 flat on a live
# capture. Nothing tells the two apart, and nothing needs to: a restart is the
# answer to both, since it logs in again exactly as either button would.
#
# The panel's grey has a floor as well, because the game paints black for a moment
# on every start and that frame read as this sheet. The most common max(r, g, b)
# in the box is 32 to 36 on the three committed dialogs, none with a pixel under
# 30, against 0 on every pixel of the black start-up frame. Supercell's splash
# right after it is part black and part dim glow: 0.72 of the box dark and flat
# with no floor, 0.37 with it.
IDLE_DIALOG_BOX = (400, 340, 1200, 560)
IDLE_DIALOG_FLOOR = 16
IDLE_DIALOG_DARK = 0.7

# 與伺服器連線中斷 / 另一部裝置正在連接到這座村莊, which is what the game shows when
# the same account opens it somewhere else: the player's phone, or the other
# emulator. It is the same sheet again, so `idle_disconnected` reads it too, and
# the restart that answers the other two logs the other device out. The title
# tells it apart: measured live on 2026-10-09 by opening the game on MuMu under
# LDPlayer, once on the village and once mid-battle, its ink reaches x 658 on
# every frame, against 531 for 還在嗎？ and 568 for 連線已中斷. The line closes
# above too, since ink reaching further right is something else crossing the
# title row. `back` pressed at the sheet does nothing, tried live the same day.
SESSION_TITLE_BOX = (400, 360, 1200, 405)
SESSION_TITLE_INK = 170
SESSION_TAKEN_REACH = (613, 700)

# 正在載入. The bar the game draws while it connects, which is where a game sits
# when the server will not answer: measured twice in one night at 25 to 40
# minutes each, with the fill never moving off 1%. The bar is UI painted over a
# splash that changes with the season, so what is read is the bar alone — the
# right-hand end of its grey plate, clear of the 正在載入 label written across
# its middle, and the purple fill at its left end, which is what no other screen
# carries. A plate pixel counts whether it is still grey or already purple, so
# a bar that has crept along reads the same as one stuck at the start. Swept
# over 11 464 recorded frames: the twenty that were this screen read 0.887 on
# the fill, a grey strip alone reaches 1.000 on a result screen, and no other
# frame puts more than 0.006 of purple in the fill box. Both are required, and
# the fill is what makes it clean.
LOADING_PLATE = (860, 763, 985, 772)
LOADING_FILL = (602, 760, 612, 776)
LOADING_PLATE_FLAT = 0.9
LOADING_FILL_PURPLE = 0.5

# 首領，歡迎回來 / 你的村莊被襲擊了, the report the game opens on after the
# village was raided while nobody was in it. Its one green 確定 sits inside
# `RETURN_HOME_BOX`, so `battle_over` alone took it for a result screen:
# `uncovered` then refused to press `back` at what it thought was a battle, and
# `_settle_game` waited out its whole patience beneath it. `back` closes it.
# Read off the red ribbon the title is written on and the pale sheet beside
# 確定: the builder base's report measured 1.00 on both, against at most 0.10 of
# ribbon (`battle_dimmed_by_popup`) and 0.83 of sheet (`settings_window`) over
# every committed fixture. The home village's report has not been recorded.
WELCOME_RIBBON_BOX = (240, 80, 620, 145)
WELCOME_SHEET_BOX = (270, 705, 700, 800)
WELCOME_RIBBON_RED = 0.5
WELCOME_SHEET_PALE = 0.9
# 魔法護盾, the sheet a tap on the shield's plate opens. Its 繼續 is green and
# sits in `RETURN_HOME_BOX` too, so `battle_over` took it for a result screen and
# `uncovered` refused to press `back` at it, which left `ai_coc stock` reading
# nothing. Read off the purple ribbon its title is written on: 0.889 of this box
# against at most 0.242 over 966 recorded frames, that one a 勝利之星 reward sheet.
# `back` closes it, checked live: the sheet read here, `uncovered` pressed back,
# and the home village read again.
SHIELD_RIBBON_BOX = (620, 255, 980, 315)
SHIELD_RIBBON_PURPLE = 0.6
# 已收到勝利之星獎勵, the sheet the game raises over the village when the day's
# star bonus is won, a few times a day. Its one 確定 sits in `RETURN_HOME_BOX`
# too, so `battle_over` took it for a result screen: `uncovered` refused to press
# `back` at it, an attack series ended on `no_attack_menu` beneath it, and
# `_settle_game` waited out its patience. `back` closes it, checked live on
# 2026-10-14. Read off its blue panel beside that button: 0.759 of this box on
# the sheet, against 0.0 on every other frame whose button passes the 回營 test,
# and 0.598 on the 更多設定 page, which has no such button.
STAR_PANEL_BOX = (230, 290, 1370, 640)
STAR_PANEL_BLUE = 0.4
# The same sheet as the game draws it since 2026-12: brown, its button a 領取
# higher up, at (682-917, 667-747), so nothing above reads it, and a wait for the
# village sat 32 s beneath it on 2026-12-27. Read off its five silver stars, 7 px
# square in the middle of each and 222 at the lowest on nine frames, the wood
# between them, 124 at the highest, and the button's green right of its word.
STAR_CLAIM_STARS = tuple((x, 300) for x in (497, 652, 805, 950, 1104))
STAR_CLAIM_GAPS = tuple((x, 250) for x in (574, 728, 877, 1027))
STAR_CLAIM_REACH = 3
STAR_CLAIM_SILVER = 200
STAR_CLAIM_WOOD = 150
STAR_CLAIM_BUTTON = (860, 680, 905, 735)
STAR_CLAIM_GREEN = 0.8
STAR_CLAIM = (800, 707)
# A chest's reward, whose 繼續 sits in `RETURN_HOME_BOX`, so `battle_over` took it
# for a result screen on 2026-12-27. Told by the room it stands in, which the game
# draws in the same pixels every time: 40 px squares off the reward, the button
# and 跳過. The kitchen is the star bonus box's, the hall the hammer chest's; the
# means moved 3 at most over six frames of the one and three of the other, from
# 2026-10-16 to 2026-12-27. The planks are the sword chest's of 2027-01-01, half as
# bright under its reward, and did not move over five frames of one.
CHEST_ROOMS = (
    (
        ((60, 60), (64, 36, 36)),
        ((250, 120), (42, 36, 46)),
        ((1200, 60), (44, 40, 56)),
        ((150, 600), (158, 109, 53)),
        ((400, 560), (126, 84, 42)),
        ((1100, 820), (161, 109, 61)),
        ((1400, 500), (144, 75, 22)),
    ),
    (
        ((60, 60), (55, 22, 8)),
        ((250, 120), (72, 45, 19)),
        ((1200, 60), (39, 28, 20)),
        ((150, 600), (82, 48, 32)),
        ((400, 560), (108, 74, 53)),
        ((1100, 820), (162, 107, 73)),
        ((1400, 500), (91, 66, 45)),
    ),
    (
        ((60, 350), (37, 20, 19)),
        ((250, 120), (50, 27, 20)),
        ((1500, 200), (53, 25, 7)),
        ((150, 600), (59, 35, 28)),
        ((300, 760), (74, 48, 30)),
        ((450, 820), (92, 71, 54)),
        ((1400, 500), (98, 66, 27)),
    ),
)
CHEST_ROOM_REACH = 20
CHEST_ROOM_SPREAD = 10
# 繼續 stands at more than one height: 0.39 of this box at the lowest seen, the
# hammer chest's of 2026-10-16, against none under a chest still shut or opening.
CHEST_REWARD_BUTTON = (710, 740, 880, 840)
CHEST_REWARD_GREEN = 0.2
# 活動已結束, the notice the game raises over the village when an event ends,
# its title the event's name. Its one 確認 sits in `RETURN_HOME_BOX` too, so
# `battle_over` took it for a result screen and `uncovered` refused to press
# `back` at it, which ended a crossing (#493). Read off its pale sheet on both
# sides of that button and across the top of the sheet. **The sheet does not
# always stand at one height**: the one on 2026-11-19 (`event_ended_higher.png`)
# stood 28 px above the one on 2026-10-27, and the boxes beside the button,
# which then reached y 830, ran past its foot (0.848) and left it read as a
# result screen for eight minutes; they end above both feet now. Both notices
# read 1.000 in all three boxes, against at most 0.077 above the button on
# every other frame whose button passes the 回營 test; beside it
# `welcome_back` reads 1.000 too, so the box above is the one that tells them
# apart.
EVENT_NOTICE_BOXES = ((360, 705, 660, 805), (940, 705, 1240, 805), (360, 445, 1240, 520))
EVENT_NOTICE_PALE = 0.9
# `back` at the notice has not been tried, while a tap on the dimmed map
# outside its sheet closed it, live on 2026-11-19; this is that tap.
EVENT_NOTICE_CLOSE = (300, 250)
# LDPlayer's own 儲值 promotion, which it draws over the game after a restart
# (2026-10-25, 2026-11-06, 2026-11-20): a white sheet of product tiles with a
# yellow 去儲值 button under them. Nothing the game draws reads under it, so a
# wait for the village ran out beneath it (`ldplayer_topup.png`). It sells for
# real money, so the only press it ever gets is its X, which closed it by hand
# on 2026-11-20 with the village intact underneath. Read off the button's
# yellow, 0.747 of its box against at most 0.127 (`miner_panel`) over 293
# recorded frames, and the white margins left and right of the tiles, 0.969 and
# 1.000, where every other frame has one of the two at 0.781 or less
# (`hud_settings`).
TOPUP_BUTTON_BOX = (640, 725, 960, 780)
TOPUP_BUTTON_YELLOW = 0.5
TOPUP_MARGIN_BOXES = ((364, 280, 382, 680), (1214, 280, 1236, 680))
TOPUP_MARGIN_PALE = 0.9
TOPUP_CLOSE = (1216, 167)


def _home_button(png: bytes) -> bool:
    """Whether a green button sits where the result screen draws 回營."""
    data = open_frame(png).crop(RETURN_HOME_BOX).tobytes()
    green = sum(
        data[i + 1] > 150 and data[i + 1] - data[i] > 45 and data[i + 1] - data[i + 2] > 60
        for i in range(0, len(data), 3)
    )
    return green / (len(data) // 3) >= RETURN_HOME_GREEN


def battle_over(png: bytes) -> bool:
    """Whether the battle result screen is up with its 回營 button waiting."""
    if not _home_button(png):
        return False
    return (
        not welcome_back(png)
        and not shield_sheet(png)
        and not star_bonus(png)
        and not event_ended(png)
        and not chest_reward(png)
    )


def battle_stars(png: bytes) -> int | None:
    """How many stars the battle result screen shows, None where they cannot be read off this frame.

    The three slots fill in left to right, so a gold slot right of a grey one
    is a star still flying in, and so is a slot not drawn yet: both read None.
    """
    if not battle_over(png):
        return None
    image = open_frame(png)
    for box in STAR_RIBBON_BOXES:
        ribbon = image.crop(box).tobytes()
        gold = sum(
            ribbon[i] >= 190
            and ribbon[i + 1] >= 140
            and ribbon[i + 2] <= 140
            and ribbon[i] - ribbon[i + 2] >= 90
            for i in range(0, len(ribbon), 3)
        )
        if gold / (len(ribbon) // 3) < STAR_RIBBON_GOLD:
            return None
    earned = []
    for box in STAR_BOXES:
        data = image.crop(box).tobytes()
        if sum(data) / len(data) < STAR_DRAWN:
            return None
        silver = sum(
            min(data[i : i + 3]) >= STAR_SILVER_FLOOR
            and max(data[i : i + 3]) - min(data[i : i + 3]) <= STAR_SILVER_SPREAD
            for i in range(0, len(data), 3)
        )
        earned.append(silver / (len(data) // 3) >= STAR_SILVER)
    stars = sum(earned)
    return stars if earned == [True] * stars + [False] * (3 - stars) else None


def event_ended(png: bytes) -> bool:
    """Whether the notice that an event has ended is covering the village."""
    if not _home_button(png):
        return False
    image = open_frame(png)
    for box in EVENT_NOTICE_BOXES:
        sheet = image.crop(box).tobytes()
        pale = sum(
            min(sheet[i], sheet[i + 1], sheet[i + 2]) > 200
            and max(sheet[i], sheet[i + 1], sheet[i + 2])
            - min(sheet[i], sheet[i + 1], sheet[i + 2])
            < 20
            for i in range(0, len(sheet), 3)
        )
        if pale / (len(sheet) // 3) < EVENT_NOTICE_PALE:
            return False
    return True


def topup_ad(png: bytes) -> bool:
    """Whether LDPlayer's 儲值 promotion is covering the game."""
    image = open_frame(png)
    button = image.crop(TOPUP_BUTTON_BOX).tobytes()
    yellow = sum(
        button[i] > 230 and 140 < button[i + 1] < 240 and button[i] - button[i + 2] > 120
        for i in range(0, len(button), 3)
    )
    if yellow / (len(button) // 3) < TOPUP_BUTTON_YELLOW:
        return False
    for box in TOPUP_MARGIN_BOXES:
        margin = image.crop(box).tobytes()
        pale = sum(
            min(margin[i], margin[i + 1], margin[i + 2]) > 200
            and max(margin[i], margin[i + 1], margin[i + 2])
            - min(margin[i], margin[i + 1], margin[i + 2])
            < 20
            for i in range(0, len(margin), 3)
        )
        if pale / (len(margin) // 3) < TOPUP_MARGIN_PALE:
            return False
    return True


def star_bonus(png: bytes) -> bool:
    """Whether the 勝利之星 reward sheet is covering the village."""
    if not _home_button(png):
        return False
    panel = open_frame(png).crop(STAR_PANEL_BOX).tobytes()
    blue = sum(
        panel[i + 2] > 180 and panel[i + 2] - panel[i] > 100 and panel[i + 2] - panel[i + 1] > 80
        for i in range(0, len(panel), 3)
    )
    return blue / (len(panel) // 3) >= STAR_PANEL_BLUE


def star_claim(png: bytes) -> bool:
    """Whether the 勝利之星 reward sheet with its 領取 is covering the village."""
    image = open_frame(png)

    def spot(point: tuple[int, int]) -> bytes:
        (x, y), reach = point, STAR_CLAIM_REACH
        return image.crop((x - reach, y - reach, x + reach + 1, y + reach + 1)).tobytes()

    return (
        all(min(spot(star)) >= STAR_CLAIM_SILVER for star in STAR_CLAIM_STARS)
        and all(max(spot(gap)) <= STAR_CLAIM_WOOD for gap in STAR_CLAIM_GAPS)
        and _button_ratio(image, STAR_CLAIM_BUTTON, "green") >= STAR_CLAIM_GREEN
    )


def chest_reward(png: bytes) -> bool:
    """Whether what a reward chest held is up with its 繼續."""
    image = open_frame(png)
    if _button_ratio(image, CHEST_REWARD_BUTTON, "green") < CHEST_REWARD_GREEN:
        return False

    def near(point: tuple[int, int], colour: tuple[int, int, int]) -> bool:
        (x, y), reach = point, CHEST_ROOM_REACH
        patch = image.crop((x - reach, y - reach, x + reach, y + reach))
        return all(
            abs(found - known) <= CHEST_ROOM_SPREAD
            for found, known in zip(ImageStat.Stat(patch).mean, colour, strict=True)
        )

    return any(all(near(*spot) for spot in room) for room in CHEST_ROOMS)


def welcome_back(png: bytes) -> bool:
    """Whether the raid report the game opens on is covering the village."""
    image = open_frame(png)
    ribbon = image.crop(WELCOME_RIBBON_BOX).tobytes()
    red = sum(
        ribbon[i] > 130 and ribbon[i] - ribbon[i + 1] > 80 and ribbon[i] - ribbon[i + 2] > 90
        for i in range(0, len(ribbon), 3)
    )
    if red / (len(ribbon) // 3) < WELCOME_RIBBON_RED:
        return False
    sheet = image.crop(WELCOME_SHEET_BOX).tobytes()
    pale = sum(
        min(sheet[i], sheet[i + 1], sheet[i + 2]) > 200
        and max(sheet[i], sheet[i + 1], sheet[i + 2]) - min(sheet[i], sheet[i + 1], sheet[i + 2])
        < 20
        for i in range(0, len(sheet), 3)
    )
    return pale / (len(sheet) // 3) >= WELCOME_SHEET_PALE


def shield_sheet(png: bytes) -> bool:
    """Whether the 魔法護盾 sheet is covering the village."""
    ribbon = open_frame(png).crop(SHIELD_RIBBON_BOX).tobytes()
    purple = sum(
        ribbon[i + 2] > 140
        and ribbon[i + 1] < 60
        and 60 < ribbon[i] < 140
        and ribbon[i + 2] - ribbon[i] > 50
        for i in range(0, len(ribbon), 3)
    )
    return purple / (len(ribbon) // 3) >= SHIELD_RIBBON_PURPLE


def idle_disconnected(png: bytes) -> bool:
    """Whether a dropped-session dialog is covering the game.

    Two dialogs read here and both mean the same thing to a caller: the idle
    one (還在嗎, with 重新登入遊戲) and the lost-connection one (連線已中斷, with
    再試一次). Either way the session is gone and restarting the game is what
    gets it back. A third reads here too and must not be restarted out of: see
    `session_taken`.
    """
    return _dark_panel(png, IDLE_DIALOG_FLOOR)


def dark_screen(png: bytes) -> bool:
    """Whether the dialog's box is dark and flat, black included.

    A starting game paints black and then Supercell's splash before its loading
    screen, so with no village read this is one still coming up.
    """
    return _dark_panel(png, 0)


def _dark_panel(png: bytes, floor: int) -> bool:
    data = open_frame(png).crop(IDLE_DIALOG_BOX).tobytes()
    panel = sum(
        floor <= max(data[i], data[i + 1], data[i + 2]) < 95
        and max(data[i], data[i + 1], data[i + 2]) - min(data[i], data[i + 1], data[i + 2]) < 30
        for i in range(0, len(data), 3)
    )
    return panel / (len(data) // 3) >= IDLE_DIALOG_DARK


def session_taken(png: bytes) -> bool:
    """Whether another device has logged in to this account and taken the session.

    Answered by standing down, never by a restart: logging in again here is
    what logs the player out of their phone. See `SESSION_TITLE_BOX`.
    """
    crop = open_frame(png).crop(SESSION_TITLE_BOX)
    data = crop.tobytes()
    reach = max(
        (
            i // 3 % crop.width
            for i in range(0, len(data), 3)
            if min(data[i], data[i + 1], data[i + 2]) > SESSION_TITLE_INK
        ),
        default=0,
    )
    low, high = SESSION_TAKEN_REACH
    return low < SESSION_TITLE_BOX[0] + reach < high and idle_disconnected(png)


def _purple(r: int, g: int, b: int) -> bool:
    return r > 110 and b > 110 and g < r - 40


def loading_screen(png: bytes) -> bool:
    """Whether the game is on 正在載入, which is where it waits for the server.

    Nothing on this screen answers a tap, so a loop that reads it has nothing
    to press and nothing to open: the only thing to do is wait. See the
    constants above for what is measured and why both halves are needed.
    """
    image = open_frame(png)
    plate = image.crop(LOADING_PLATE).tobytes()
    flat = sum(
        _purple(plate[i], plate[i + 1], plate[i + 2])
        or (
            max(plate[i], plate[i + 1], plate[i + 2]) - min(plate[i], plate[i + 1], plate[i + 2])
            < 25
            and 60 < max(plate[i], plate[i + 1], plate[i + 2]) < 230
        )
        for i in range(0, len(plate), 3)
    )
    fill = image.crop(LOADING_FILL).tobytes()
    purple = sum(_purple(fill[i], fill[i + 1], fill[i + 2]) for i in range(0, len(fill), 3))
    return (
        flat / (len(plate) // 3) >= LOADING_PLATE_FLAT
        and purple / (len(fill) // 3) >= LOADING_FILL_PURPLE
    )


def bar_ink(crop: Image.Image) -> list[list[bool]]:
    """A storage bar's digits: ink that is a digit's white core or touches one."""
    ink = ink_mask(crop, saturation=STOCK_BAR_SATURATION)
    core = ink_mask(crop, STOCK_BAR_CORE, STOCK_BAR_SATURATION)
    height, width = len(ink), len(ink[0])
    across = [[any(row[max(0, x - 1) : x + 2]) for x in range(width)] for row in core]
    return [
        [
            ink[y][x] and any(across[j][x] for j in range(max(0, y - 1), min(height, y + 2)))
            for x in range(width)
        ]
        for y in range(height)
    ]


def _read_row(image: Image.Image, box: tuple[int, int, int, int], tolerance: int) -> int | None:
    """One storage bar's number, read off the bar the game paints it on.

    The tighter saturation ceiling belongs to those bars rather than to rows in
    general; see `STOCK_BAR_SATURATION` for what it is holding back.

    **The village shows through to the left of the digits, so that is the one end
    a poor match is dropped from.** This is `_read_loot_row` mirrored, and the
    mirror is the bar itself: the unfilled part of a storage bar is translucent
    and the number is right-aligned against the bar's far end, so whatever the
    camera leaves behind that track lands to the left of every digit. A poor
    match with digits still to its left is a different thing — a digit this frame
    cannot read — and fails the row rather than being dropped, because dropping
    one there divides the reading by ten.

    **What is dropped is village and not a badly drawn leading digit**, and the
    only thing that settles that from a still frame is another frame of the same
    village without the bleed on it. Both cases here have one:
    `world_day_corner.png` reads what `world_day.png` reads, and the frame that
    prompted this reads what a capture of the same village two minutes earlier
    read, before the camera was parked.

    **The trim is judged by what survives it as well as by what it removed.**
    `STOCK_LEADING_TOLERANCE` decides what is removed: a real leading digit lands
    within 24 of its template and the village's own glyphs start at 28, so the
    line sits between them rather than at `STOCK_DIGIT_TOLERANCE`, where a
    collector's bubble at 28 used to pass as a leading `1`. `STOCK_TRIMMED_TOLERANCE`
    then holds whatever survives the trim of a glyph past `STOCK_DIGIT_TOLERANCE`
    to a closer match, since removing that glyph also removes the rule that one
    poor glyph fails the row.
    """
    glyphs = list(row_glyphs(bar_ink(image.crop(box))))
    trimmed = False
    while glyphs and glyphs[0][1] > min(tolerance, STOCK_LEADING_TOLERANCE):
        # Only a glyph past `tolerance` takes the row-wide rule away. One the
        # leading line alone trims leaves every digit held to `tolerance` as
        # before, which matters because a real `9` on these bars reads 27.
        trimmed = trimmed or glyphs[0][1] > tolerance
        glyphs.pop(0)
    if trimmed:
        tolerance = STOCK_TRIMMED_TOLERANCE
    if not glyphs or any(distance > tolerance for _, distance in glyphs):
        return None
    return int("".join(digit for digit, _ in glyphs))


def _double_ink(band: Image.Image, floor: int) -> list[list[bool]]:
    """`ink_mask` for the double-loot event's yellow digits; see `DOUBLE_ROW_BOUNDS`."""
    width, height = band.size
    data = band.tobytes()
    low, high = DOUBLE_INK_BLUE
    return [
        [
            min(red, green) > floor
            and abs(red - green) <= DOUBLE_INK_SPREAD
            and low * red <= blue <= high * red
            for red, green, blue in zip(
                data[y * width * 3 : (y + 1) * width * 3 : 3],
                data[y * width * 3 + 1 : (y + 1) * width * 3 : 3],
                data[y * width * 3 + 2 : (y + 1) * width * 3 : 3],
                strict=True,
            )
        ]
        for y in range(height)
    ]


def _read_loot(
    image: Image.Image,
    rows: tuple[tuple[int, int], ...],
    mask: Callable[[Image.Image, int], list[list[bool]]],
) -> LootOffer | None:
    """The three rows of the loot panel, or None when any of them does not read."""
    gold, elixir, dark = (
        _read_loot_row(image, (PANEL_LEFT, top, PANEL_RIGHT, bottom), mask) for top, bottom in rows
    )
    if gold is None or elixir is None or dark is None:
        return None
    return LootOffer(gold=gold, elixir=elixir, dark=dark)


def _read_loot_row(
    image: Image.Image,
    box: tuple[int, int, int, int],
    mask: Callable[[Image.Image, int], list[list[bool]]],
) -> int | None:
    """One row of the loot panel, with the village showing through it dropped.

    The right of the digits is the one end a poor match can be dropped from,
    because it is the only end with room to spare: loot runs to seven figures and
    the leftmost of those starts at the box's own edge, so a left-end intruder
    cannot be told from the first digit by position. It is not that the village
    never bleeds in there — `_lit_floor` was written for a theme that does — only
    that nothing here can trim it. Dropping a right-end match rather than failing
    the row is the opposite of `_read_row` and deliberately so: `read_scout`
    returning None means "no opponent on screen", so one speckle of village would
    leave the loop waiting out a search it had already paid for.

    A poor match with digits still to its right is different in kind: it is a
    digit this frame cannot read, and dropping it silently divides the number by
    ten. Measured on one opponent's gold row, the second 7 of 1 047 758 swung
    between 14 and 42 bits off its template from frame to frame, so four readings
    in ten came back as 104 758 — which a 500k threshold skips outright. The row
    fails instead, and the caller reads the next frame.
    """
    crop = image.crop(box)
    for floor in (_lit_floor(crop), _dimmed_floor(crop)):
        if floor is None:
            break
        glyphs = list(row_glyphs(mask(crop, floor)))
        while glyphs and glyphs[-1][1] > LOOT_DIGIT_TOLERANCE:
            glyphs.pop()
        if any(distance > LOOT_DIGIT_TOLERANCE for _, distance in glyphs):
            continue
        if digits := "".join(digit for digit, _ in glyphs):
            return int(digits)
    return None


def _lit_floor(crop: Image.Image) -> int:
    """The fixed floor, raised where this row is bright enough to need it.

    **A bright village theme bleeds into the panel from both ends**, and the
    fixed floor is what lets it. Measured on a football-stadium opponent, the
    gold row's thousands space filled in so `02 9` came through as one 58 px
    span — no cut leaves two halves the size of a digit, so it read
    `NOT_A_GLYPH` — while the elixir row picked up an extra glyph at its *left*
    end, which nothing can trim: a seven-figure reading starts at the box's own
    edge, so `PANEL_LEFT` cannot move right. The whole panel then read as no
    opponent for an entire battle, and `_wait_out_battle` could only report that
    it had no idea how the round went.

    The digits are the brightest thing in their row and what bleeds in is not,
    so the same ratio `_dimmed_floor` already scales by separates them here —
    this is that mechanism pointed the other way. **It only ever raises**, which
    is what keeps every dim frame reading exactly as it did: a row peaking below
    `LOOT_INK_BRIGHTNESS / DIM_INK_RATIO` gets the fixed floor unchanged, so a
    popup's dimmed panel and a half-painted one in a transition are untouched.

    Scaling in both directions was measured and is not safe. Always scaling
    reads a transition frame's half-drawn gold row — peaking at 168 where its
    neighbours reach 195 — as 1289 where the number is 1 289 828, which a
    threshold then skips as poor. Swept over 4 700 frames, raise-only at this
    ratio reads 87 rows that failed outright and leaves every other reading
    identical; at 0.90 it starts truncating (1 660 000 as 166 000) and drops
    `scout_dim_dark`, and at 0.80 it recovers 39.

    **What the sweep cannot say is whether a row it gained is right**, since
    there was no prior reading to compare one against. Most of the 87 are
    consecutive frames of one battle whose numbers fall monotonically as the
    loot drains, which no speckle produces; two were checked against the digits
    visible on the frame and are the fixtures behind this. The one direction it
    does settle outright is the builder base, where this box is battlefield: 0
    of 3 214 frames gained anything.

    **This replaces the fixed attempt rather than adding one**, so a bright row
    whose digits sit between the fixed floor and the raised one is lost rather
    than retried. Nothing in the corpus does, and the alternative is worse: a
    row that failed at the raised floor failed with the bleed already excluded,
    so dropping back to the fixed floor could only re-admit it.
    """
    return max(LOOT_INK_BRIGHTNESS, int(max(crop.tobytes()) * DIM_INK_RATIO))


def _dimmed_floor(crop: Image.Image) -> int | None:
    """An ink floor scaled to this row, or None when the row is not dimmed at all.

    **None for anything that reaches the fixed floor**, and that guard is the
    whole of what keeps this safe. Scaling it on every row instead lowers the
    floor slightly on ordinary frames too — a row peaking at 220 lands at 187
    rather than 190 — which is enough village speckle to turn a row that had
    honestly failed into a short number. Swept over every frame here, that read
    a scout panel's gold as 1 and another's elixir as 2, and a loop believing
    those skips an opponent holding half a million.
    """
    # Every byte of an RGB crop, which is the brightest channel of the brightest
    # pixel — the same answer a per-pixel scan gives, an order of magnitude faster.
    brightest = max(crop.tobytes())
    if brightest >= LOOT_INK_BRIGHTNESS:
        return None
    return int(brightest * DIM_INK_RATIO)


def _orange_ratio(image: Image.Image, box: tuple[int, int, int, int]) -> float:
    data = image.crop(box).tobytes()
    orange = sum(
        data[i] > 190 and 110 < data[i + 1] < 205 and data[i + 2] < 110
        for i in range(0, len(data), 3)
    )
    return orange / (len(data) // 3)


def skip_offered(png: bytes) -> bool:
    """Whether 下一個 is on screen, which takes none of the loot digits to answer.

    `read_scout` says None both for 正在搜尋對手 and for an opponent whose loot
    panel this frame cannot read, and those want opposite things from a caller:
    the first is worth waiting out and the second is worth leaving. This is the
    only part of that screen that separates them, because it is read off one
    saturated orange rather than off the digits — the same test `can_skip`
    already uses, asked without needing a whole `ScoutView` to exist first.
    """
    image = open_frame(png)
    return _orange_ratio(image, NEXT_BUTTON_BOX) >= BUTTON_ORANGE


def panel_peak(png: bytes) -> int:
    """How bright the brightest pixel of the loot panel is, over its three rows.

    The measurement `panel_drawn` decides on, handed back as the number so a
    caller can put it in the log. A refusal that says only that it refused
    leaves whoever reads the run unable to tell a screen caught mid-fade from
    one this threshold is wrong about.
    """
    image = open_frame(png)
    return max(
        max(image.crop((PANEL_LEFT, top, PANEL_RIGHT, bottom)).convert("L").tobytes())
        for top, bottom in ROW_BOUNDS
    )


def panel_drawn(png: bytes) -> bool:
    """Whether the scout screen has finished fading in, read off the loot panel's own peak.

    **`can_skip` means two opposite things on a frame that has not**, and only
    one of them is safe to act on. The 下一個 button being absent is how the
    countdown having expired is recognised, and a caller reads that as a battle
    it has no choice but to play; a button that has simply not painted yet reads
    exactly the same. Measured over 56 recorded scout frames, every reading of
    `can_skip=False` came from the second kind, and two rounds of one evening
    sent an army at an opponent nobody had evaluated because of it.

    Only the search loop asks this, and only about a frame `read_scout` has
    already answered on. `_wait_out_battle` polls the same panel through that
    reader while a battle runs, and there a dim panel is an event popup over
    settled numbers — which `DIM_INK_RATIO` is built to read and this would
    refuse.
    """
    return panel_peak(png) >= PANEL_DRAWN_BRIGHTNESS


def attack_menu_open(png: bytes) -> bool:
    """Whether the 多人遊戲 menu is up with its 尋找對戰目標 button.

    The attack loop opens with taps that only mean anything on the home village.
    An agent job that finished somewhere else would otherwise send them into
    whatever screen was left showing.
    """
    image = open_frame(png)
    return _orange_ratio(image, FIND_MATCH_BOX) >= BUTTON_ORANGE


def _button_ratio(image: Image.Image, box: tuple[int, int, int, int], hue: str) -> float:
    """How much of this box is the game's own button green or red."""
    data = image.crop(box).tobytes()
    lit = sum(
        (data[i + 1] > 150 and data[i + 1] - max(data[i], data[i + 2]) > 45)
        if hue == "green"
        else (data[i] > 150 and data[i] - max(data[i + 1], data[i + 2]) > 80)
        for i in range(0, len(data), 3)
    )
    return lit / (len(data) // 3)


def _panel_ratio(image: Image.Image, box: tuple[int, int, int, int]) -> float:
    """How much of this box is the cream a full-screen dialog is drawn on."""
    data = image.crop(box).tobytes()
    pale = sum(
        data[i] > 215
        and data[i + 1] > 205
        and data[i + 2] > 185
        and max(data[i], data[i + 1], data[i + 2]) - min(data[i], data[i + 1], data[i + 2]) < 45
        for i in range(0, len(data), 3)
    )
    return pale / (len(data) // 3)


def night_attack_menu(png: bytes) -> bool:
    """Whether the builder base's 開始進攻 dialog is up with its 立即尋找 button.

    The builder base's own attack button sits in the same corner as the home
    village's, so the tap that opens this is the tap that opens the other; only
    what comes up separates them, and `attack_menu_open` does not recognise this
    one. Without this, a loop pointed at the builder base spends every attempt
    tapping a dialog it cannot see and reports the game as stuck.

    Two features rather than one, because a village is mostly grass and the
    button is green; see the constants for the frames each half lets through.
    """
    image = open_frame(png)
    return (
        _button_ratio(image, NIGHT_FIND_BOX, "green") >= NIGHT_FIND_GREEN
        and _panel_ratio(image, NIGHT_PANEL_BOX) >= NIGHT_PANEL_PALE
    )


def _plank_ratio(image: Image.Image, box: tuple[int, int, int, int]) -> float:
    """How much of this box is the 聖水車 sheet's own orange plank.

    Wood rather than grass: red well ahead of blue with green in between, which
    the game's greens and blues fail outright. **It does not separate the plank
    from every orange the game draws** — the wall highlight at (255, 71, 0) and
    a fire at (255, 140, 24) both satisfy all four conditions — and it is not
    asked to: what excludes those is where the boxes are, and the pair of them
    is what makes that hold. See the constants for the frames that get closest.
    """
    data = image.crop(box).tobytes()
    wood = sum(
        data[i] > 120
        and data[i] - data[i + 2] > 70
        and data[i] - data[i + 1] > 25
        and data[i + 1] > data[i + 2]
        for i in range(0, len(data), 3)
    )
    return wood / (len(data) // 3)


def loot_cart_open(png: bytes) -> bool:
    """Whether the builder base's 聖水車 sheet is up, whatever its button says.

    Tapping the cart opens this rather than collecting outright, so a caller
    that stopped at the tap has collected nothing at all — which is what the
    storage bars said the first time this was tried.

    **Read off the sheet rather than off its 收集 button**, because the game
    greys that button and a grey one used to read as no sheet at all: the run
    then reported that it could not find the cart and left the sheet standing
    over the village. `loot_cart_ready` is the button's own question.
    """
    image = open_frame(png)
    if not (
        _plank_ratio(image, CART_PLANK_ABOVE) >= CART_PLANK
        and _plank_ratio(image, CART_PLANK_BESIDE) >= CART_PLANK
    ):
        return False
    data = image.crop(CART_X_BOX).tobytes()
    reds = sum(
        data[i] >= 180 and data[i + 1] <= 80 and data[i + 2] <= 80 for i in range(0, len(data), 3)
    )
    return reds / (len(data) // 3) >= CART_X_RED


def loot_cart_ready(png: bytes) -> bool:
    """Whether that sheet's 收集 is live, which is not the same as the sheet being up.

    Measured live, a builder base with both storages exactly at capacity draws
    it a flat (178, 178, 178) — no button green at all — over a cart holding
    135 843 elixir.

    **Nothing here knows why the game locked it, and the sheet offers two
    reasons at once.** That frame's own body reads 暫無新的防禦獎勵, so a cart
    with nothing new in it is as good a candidate as a storage with no room —
    and a cart the loop emptied minutes ago is the commoner of the two. So this
    answers whether pressing it would buy anything and stops there. What
    separates the two is the line beside the button, which `loot_cart_load`
    reads; this said that number needed an ink rule of its own, and it does not.
    """
    return _button_ratio(open_frame(png), CART_COLLECT_BOX, "green") >= CART_COLLECT_GREEN


def loot_cart_load(png: bytes) -> tuple[int, int] | None:
    """What the cart's sheet says it holds and holds at most, or None where it will not read.

    **This is what tells a locked cart the loop just emptied from one filling
    behind a storage with no room**: the first is nothing to act on and the
    second is a village banking elixir in its cart until that fills too.
    `loot_cart_ready` reads the button and so cannot say which.

    **The ceiling is the second half of the same line**, and it is what lets the
    cart count as a storage of its own: the builder base keeps elixir in it past
    what the storages take, so a run filling that village fills this too, and
    how full it is is a share of the number written here rather than of one
    anybody typed in. It grows with the village like every other ceiling —
    1 000 000 on the first sheet this loop opened, 1 600 000 on the committed ones.

    **Gated on the sheet being up, and that gate is load-bearing rather than
    tidy.** The builder base's own card row writes its `xN` corners at y 742-760
    where these digits sit at y 747-767, so no box can separate them: ungated,
    this answers on 315 of the 4 304 frames recorded here and on four of the
    committed ones — `night_cards.png` reads 4 — and two of those 315 read
    **0**, which is exactly the answer a caller would believe as an empty cart.

    Two numbers with the `/` between them, or nothing. The line is cut at the
    spaces either side of the `/` rather than at a glyph that matches badly
    (see `CART_SPACE`), so a digit that fails leaves its number unread instead
    of splitting it, and a line the spaces cut into anything but three words is
    unread too. A glyph lost off **either** end still leaves a number, so
    135 843 can come back as 35 843, and 1 600 000 as 160 000. **The second is the one that
    costs now that the share is read**, since a ceiling a tenth of the real one
    makes a cart holding 150 000 look full. What rules most of it out is that a
    cart cannot hold more than it takes: past 160 000 the pair is unread rather
    than believed. Under that nothing on this line can rule it out, so it is
    named here rather than guarded: no sheet recorded on this machine has lost
    a glyph off either end.
    """
    if not loot_cart_open(png):
        return None
    mask = ink_mask(open_frame(png).crop(CART_HELD_BOX), saturation=STOCK_INK_SATURATION)
    words: list[str] = []
    end: int | None = None
    for left, right in glyph_columns(mask):
        # Two digits can touch and come through as one span: the line would not
        # read on five looks in a row while the cart held 749 000, and the run
        # stood down on the storages alone.
        if right - left > MAX_GLYPH_WIDTH and (
            halves := _split(mask, left, right, MIN_GLYPH_ROWS)
        ):
            read = "".join(
                digit if distance <= CART_HELD_TOLERANCE else "?" for digit, distance in halves
            )
        elif (pattern := signature(mask, left, right)) is None:
            continue
        elif right - left <= CART_ONE_WIDTH:
            read = "1"
        else:
            digit, distance = nearest(pattern)
            read = digit if distance <= CART_HELD_TOLERANCE else "?"
        # Only ink that read as something moves the spacing, so a scrap too
        # short to measure cannot open a word of its own.
        if end is None or left - end > CART_SPACE:
            words.append("")
        end = right
        words[-1] += read
    if len(words) != 3 or len(words[1]) != 1 or not (words[0] + words[2]).isdigit():
        return None
    held, capacity = int(words[0]), int(words[2])
    if held > capacity:
        return None
    return held, capacity


def in_battle(png: bytes) -> bool:
    """Whether a battle is on screen, by the red plate that leaves one.

    The question `card_groups` was standing in for, and could not answer: a card
    row says something card-shaped is along the bottom of the frame, which the
    game's own panels have as readily as a battle does. The plate in the corner
    — 放棄 in the home village, 結束戰鬥 in the builder base and on the scout
    screen — is on none of those panels.

    **False does not mean the battle is over**, and a caller reusing this on its
    own has to know it: the game dims the whole screen behind its own popups,
    which takes the plate under the red floor as readily as it takes the loot
    digits (`battle_dimmed_by_popup.png`, a home battle at 66% with two minutes
    left, reads 0.0000), and the builder base draws no plate at all until its
    countdown ends. What this answers is "a battle is definitely on screen",
    which is what a filter guarding a `back` press wants; "the battle has ended"
    is `battle_over`'s question and stays with it.
    """
    return _button_ratio(open_frame(png), ABANDON_BOX, "red") >= ABANDON_RED


def battle_speed(png: bytes) -> Literal[1, 4] | None:
    """The speed the battle's speed button says is playing, or None with no button up."""
    image = open_frame(png)
    if _button_ratio(image, SPEED_BOX, "green") < SPEED_GREEN:
        return None
    data = image.crop(SPEED_BOX).tobytes()
    ink = sum(min(data[i : i + 3]) > SPEED_INK_BRIGHTNESS for i in range(0, len(data), 3))
    if ink < SPEED_LABEL_INK:
        return None
    return 4 if ink >= SPEED_FAST_INK else 1


def searching_opponent(png: bytes) -> bool:
    """Whether the builder base matchmaker is still looking, by its 取消 button.

    This screen has no timer on it and no other feature to read: it is a pale
    field, the word 正在搜尋對手, and one red button. The button is what says the
    search is still running, and therefore what a caller waits on — and what it
    taps when the wait has gone on long enough to be worth restarting.
    """
    image = open_frame(png)
    return _button_ratio(image, SEARCHING_BOX, "red") >= SEARCHING_RED


def home_search(png: bytes) -> bool:
    """Whether the home village's search screen is up, by its 回營 plate over the blur.

    Still searching or given up, the way out is the same plate, which `back`
    does not reach.
    """
    image = open_frame(png)
    plate = image.crop(SEARCH_PLATE_BOX).tobytes()
    beige = sum(
        r >= 190 and g >= 170 and 130 <= b <= 170 and r - b >= 40
        for r, g, b in zip(plate[::3], plate[1::3], plate[2::3], strict=True)
    )
    if beige / (len(plate) // 3) < SEARCH_PLATE_BEIGE:
        return False
    blur = image.crop(SEARCH_BLUR_BOX).tobytes()
    grey = sum(
        50 <= b <= 130 and b > max(r, g) + 5 and b - min(r, g) <= 40
        for r, g, b in zip(blur[::3], blur[1::3], blur[2::3], strict=True)
    )
    return grey / (len(blur) // 3) >= SEARCH_BLUR_GREY


def _badged(image: Image.Image, centre: int) -> bool:
    """Whether this slot carries a card's level badge, which the empty one does not."""
    data = image.crop((
        centre + BADGE_LEFT,
        BADGE_TOP,
        centre + BADGE_RIGHT,
        BADGE_BOTTOM,
    )).tobytes()
    lit = sum(
        max(data[i], data[i + 1], data[i + 2]) > BADGE_BRIGHTNESS for i in range(0, len(data), 3)
    )
    if lit / (len(data) // 3) >= BADGE_LIT:
        return True
    plate = image.crop((
        centre + BADGE_PLATE_LEFT,
        BADGE_PLATE_TOP,
        centre + BADGE_PLATE_RIGHT,
        BADGE_PLATE_BOTTOM,
    )).tobytes()
    pixels = [plate[i : i + 3] for i in range(0, len(plate), 3)]
    dark = sum(max(p) < 80 and max(p) - min(p) < 25 for p in pixels)
    ink = sum(max(p) > BADGE_BRIGHTNESS for p in pixels)
    return dark / len(pixels) >= BADGE_PLATE_DARK and ink / len(pixels) >= BADGE_PLATE_INK


def _rejoined(spans: list[tuple[int, int]], columns: bytes) -> list[tuple[int, int]]:
    """Pieces a dark seam cut one card into, put back together; see `CARD_SPAN`.

    `columns` is the strip's brightness per column, which is what says whether
    the piece being joined onto starts on a selected card's white border; see
    `CARD_SELECTED_SPAN` for what that changes.
    """
    joined: list[tuple[int, int]] = []
    for left, right in spans:
        fragment = bool(joined) and joined[-1][1] - joined[-1][0] < CARD_SPAN[0]
        selected = fragment and columns[joined[-1][0]] >= CARD_SELECTED_EDGE
        seam = fragment and left - joined[-1][1] <= CARD_SEAM
        if (selected or seam) and right - left < CARD_SLIVER:
            continue
        ceiling = CARD_SPAN[1]
        if selected and columns[right - 1] >= CARD_SELECTED_EDGE:
            ceiling = CARD_SELECTED_SPAN
        if (
            fragment
            and right - left < CARD_SPAN[0]
            and CARD_SPAN[0] <= right - joined[-1][0] <= ceiling
            and (selected or not _two_cards(joined[-1], (left, right), columns))
        ):
            joined[-1] = (joined[-1][0], right)
        else:
            joined.append((left, right))
    return joined


def _two_cards(before: tuple[int, int], after: tuple[int, int], columns: bytes) -> bool:
    """Whether two pieces stand either side of the space between two cards; see `CARD_SPACING`."""
    return (
        after[0] - before[1] >= CARD_SPACING
        and min(columns[before[1] : after[0]]) <= CARD_OUTLINE
        and min(before[1] - before[0], after[1] - after[0]) >= CARD_THIRD
    )


def _unseamed(spans: list[tuple[int, int]], columns: bytes) -> list[tuple[int, int]]:
    """A card that more than one seam broke, put back together; see `CARD_OUTLINE`."""
    out: list[tuple[int, int]] = []
    start = 0
    while start < len(spans):
        end = start
        while (
            end + 1 < len(spans)
            and spans[end + 1][1] - spans[end + 1][0] < CARD_SPAN[0]
            and spans[end + 1][1] - spans[start][0] <= CARD_SPAN[1]
            and spans[end + 1][0] - spans[end][1] <= CARD_SPLIT
            and min(columns[spans[end][1] : spans[end + 1][0]], default=0) > CARD_OUTLINE
        ):
            end += 1
        if (
            end > start
            and spans[start][1] - spans[start][0] < CARD_SPAN[0]
            and CARD_SPAN[0] <= spans[end][1] - spans[start][0]
        ):
            out.append((spans[start][0], spans[end][1]))
            start = end + 1
        else:
            out.append(spans[start])
            start += 1
    return out


def card_groups(png: bytes) -> list[list[int]]:
    """Card centres in the battle row, split into the groups the game lays them out in.

    How many cards fall in each group depends on the army, so callers are meant
    to read the first group as the main troops and the rest as one-off drops,
    rather than trying to name which group is which. The one card that breaks
    this is the crate card after the troops (`BADGE_PLATE_DARK`), which stands
    in a group of its own.

    Only valid on a full row. A spent card greys out below the detection floor
    and the row fragments, at which point the battlefield visible past its ends
    reads as a card too.

    A card whose own artwork is dark enough to break the strip is put back
    together before anything is measured, because a piece narrow enough to be
    dropped takes the whole card with it; `CARD_SPAN` is what that costs and how
    it is judged.
    """
    image = open_frame(png)
    strip = image.crop((0, CARD_TOP, image.width, CARD_BOTTOM)).convert("L")
    columns = strip.resize((image.width, 1), Image.Resampling.BILINEAR).tobytes()
    pieces: list[tuple[int, int]] = []
    start: int | None = None
    for x in range(image.width + 1):
        lit = x < image.width and columns[x] > CARD_LIT_BRIGHTNESS
        if lit and start is None:
            start = x
        elif not lit and start is not None:
            pieces.append((start, x))
            start = None
    spans = [
        span
        for span in _unseamed(_rejoined(pieces, columns), columns)
        if span[1] - span[0] >= CARD_MIN_WIDTH
    ]
    if len(spans) > 1 and spans[1][0] - spans[0][1] < CARD_EDGE_GAP:
        spans = spans[1:]
    spans = [span for span in spans if _badged(image, (span[0] + span[1]) // 2)]
    groups: list[list[int]] = []
    for index, (left, right) in enumerate(spans):
        if index == 0 or left - spans[index - 1][1] > CARD_GROUP_GAP:
            groups.append([])
        groups[-1].append((left + right) // 2)
    return groups


def counted_cards(png: bytes, slots: Sequence[int], floor: float = COUNT_WHITE_RATIO) -> list[int]:
    """Which of these cards show an `xN` count, which is to say troops or spells.

    Heroes and the siege machine are the ones without it, which is what lets the
    attack loop drop those and leave spells alone. `floor` is the builder
    base's own line there; see `NIGHT_COUNT_WHITE_RATIO`.
    """
    image = open_frame(png)
    counted: list[int] = []
    for centre in slots:
        data = image.crop((
            centre + COUNT_LEFT,
            COUNT_TOP,
            centre + COUNT_RIGHT,
            COUNT_BOTTOM,
        )).tobytes()
        white = sum(
            max(data[i], data[i + 1], data[i + 2]) > INK_BRIGHTNESS + 25
            and max(data[i], data[i + 1], data[i + 2]) - min(data[i], data[i + 1], data[i + 2])
            < 60
            for i in range(0, len(data), 3)
        )
        if white / (len(data) // 3) >= floor:
            counted.append(centre)
    return counted


def card_count(png: bytes, slot: int) -> int | None:
    """The `xN` on one card, or None when the artwork behind it swallows the digits.

    Lets a one-off drop be tapped as many times as the card actually holds
    instead of a fixed guess.

    **Read from the right, where the count is aligned.** Each digit is matched
    within `COUNT_DIGIT_TOLERANCE`, and the first glyph that matches none ends
    the count, which then counts only if that glyph is an `x`: one at least
    `COUNT_X_MIN` wide. A pale illustration runs into the `x` from the left
    and widens it, which is why there is no upper bound. Reading left to right
    from the `x` instead cut a two-digit count's `x` off (x44 read 4), and with
    no tolerance a four-pixel sliver past the last digit matched a 1 at 31 bits
    and turned a card of twelve into one of a hundred and twenty-one;
    `COUNT_END` leaves such a sliver out.

    **This reads the home village only, and reports the builder base as
    unreadable rather than wrongly.** The two write the count differently — `x4`
    here against `4x` there — and the builder base draws it half as big again,
    18 px against 9 to 15. Its rightmost glyph is the `x`, which matches no
    digit, so no count is read; read as digits, its 4 comes back as a 9, 23 bits
    off — inside `COUNT_DIGIT_TOLERANCE`, so it would be believed. A count
    nobody can read costs the fallback tap count; a count read as more than
    twice what the card holds costs the burst that follows it.
    """
    image = open_frame(png)
    band = image.crop((slot + COUNT_READ_LEFT, COUNT_TOP, slot + COUNT_RIGHT, COUNT_BOTTOM))
    mask = ink_mask(band, COUNT_INK_BRIGHTNESS)
    spans = [
        (a, b) for a, b in glyph_columns(mask) if b - a > 3 and a + COUNT_READ_LEFT < COUNT_END
    ]
    # Read from the right, where the count is aligned: digits for as long as
    # they match, and then its `x`, which matches no digit (50 bits or more off
    # every one) and is at least `COUNT_X_MIN` wide: a pale card's art runs
    # into it from the left and widens it. Art left of the `x` is not read.
    digits = ""
    while spans:
        left, right = spans.pop()
        pattern = signature(mask, left, right)
        if pattern is None:
            continue
        digit, distance = nearest(pattern)
        if distance > COUNT_DIGIT_TOLERANCE:
            is_x = right - left >= COUNT_X_MIN
            return int(digits) if digits and is_x else None
        digits = digit + digits
    return None


def _corner(image: Image.Image, slot: int) -> bytes:
    return (
        image
        .crop((slot + COUNT_LEFT, COUNT_TOP, slot + COUNT_RIGHT, COUNT_BOTTOM))
        .convert("L")
        .tobytes()
    )


def card_drained(before: bytes, after: bytes, slots: Sequence[int]) -> list[int]:
    """Which of these counted cards actually put something on the field.

    The `xN` corner is repainted whenever a card loses one, which answers the
    question the loop keeps asking — did that drop land — without needing to read
    the number, and without believing a banner that means four different things.
    """
    first, second = open_frame(before), open_frame(after)
    drained: list[int] = []
    for centre in slots:
        moved = sum(
            abs(a - b) > CARD_CORNER_INK
            for a, b in zip(_corner(first, centre), _corner(second, centre), strict=False)
        )
        if moved >= CARD_CORNER_PIXELS:
            drained.append(centre)
    return drained


def field_units(png: bytes, slots: Sequence[int]) -> list[int]:
    """Which of these cards have their unit alive on the field, by its health bar.

    This is the only thing such a card says. It stays lit and stays counted
    once the unit is down — a hero's has become the ability button — so nothing
    else on it moves.

    A unit, not a hero: measured on a recorded run, the game draws the same bar
    over a siege machine, so the caller cannot use this to tell the two apart.
    """
    image = open_frame(png)
    down: list[int] = []
    for centre in slots:
        data = image.crop((
            centre - HERO_BAR_HALF_WIDTH,
            HERO_BAR_TOP,
            centre + HERO_BAR_HALF_WIDTH,
            HERO_BAR_BOTTOM,
        )).tobytes()
        green = sum(
            data[i + 1] > HERO_BAR_MIN_GREEN
            and data[i + 2] < HERO_BAR_MAX_BLUE
            and data[i + 1] - data[i] > 60
            for i in range(0, len(data), 3)
        )
        if green / (len(data) // 3) >= HERO_BAR_GREEN:
            down.append(centre)
    return down


def army_strength(png: bytes) -> tuple[int, int] | None:
    """Trained and total army size off the 我的軍隊 screen, or None if not on it.

    Checked before the attack is confirmed, because the search fee is charged
    after that and an army still being trained is not worth paying it for.
    """
    image = open_frame(png)
    mask = ink_mask(image.crop(ARMY_BOX), ARMY_INK_BRIGHTNESS)
    found = split_numbers(mask, ARMY_DIGIT_TOLERANCE)
    if len(found) != 2:
        return None
    return found[0], found[1]


def freeze_cards(png: bytes, slots: Sequence[int]) -> list[int]:
    """Which of these spell cards hold freeze, the one spell worth holding back.

    Both halves of cyan are asked for; see `FREEZE_BLUE` for what the green one
    alone lets through.
    """
    image = open_frame(png)
    frozen: list[int] = []
    for centre in slots:
        data = image.crop((
            centre - SPELL_ART_HALF_WIDTH,
            SPELL_ART_TOP,
            centre + SPELL_ART_HALF_WIDTH,
            SPELL_ART_BOTTOM,
        )).tobytes()
        pixels = len(data) // 3
        green = sum(data[i + 1] for i in range(0, len(data), 3)) / pixels
        blue = sum(data[i + 2] for i in range(0, len(data), 3)) / pixels
        if green > FREEZE_GREEN and blue > FREEZE_BLUE:
            frozen.append(centre)
    return frozen


def live_cards(png: bytes, slots: Sequence[int]) -> list[int]:
    """Which of these card-row positions still have something left to deploy.

    Lets the attack loop keep emptying only the cards that are not done yet,
    rather than guessing a tap count that a bulk troop card would outlast.
    """
    image = open_frame(png)
    live: list[int] = []
    for centre in slots:
        data = image.crop((
            centre - CARD_HALF_WIDTH,
            CARD_TOP,
            centre + CARD_HALF_WIDTH,
            CARD_BOTTOM,
        )).tobytes()
        spread = sum(
            max(data[i], data[i + 1], data[i + 2]) - min(data[i], data[i + 1], data[i + 2])
            for i in range(0, len(data), 3)
        )
        if spread / (len(data) // 3) > CARD_SPENT_SATURATION:
            live.append(centre)
    return live


def selected_cards(png: bytes, slots: Sequence[int]) -> list[int]:
    """Which of these cards the game is drawing selected, by the white border.

    A selected card is the one the next tap on the field deploys from, and the
    builder base's second stage opens with the surviving machine's card in that
    state. The border is what `CARD_SELECTED_EDGE` measures: 249 to 255 bright
    at both edges of the card against at most 130 for one at rest, read off the
    same averaged strip `card_groups` cuts the row on. A three-column window
    either side covers the pixel or two a centre moves between frames.
    """
    image = open_frame(png)
    strip = image.crop((0, CARD_TOP, image.width, CARD_BOTTOM)).convert("L")
    columns = strip.resize((image.width, 1), Image.Resampling.BILINEAR).tobytes()
    half = CARD_SELECTED_SPAN // 2
    selected: list[int] = []
    for centre in slots:
        left = columns[centre - half - 1 : centre - half + 2]
        right = columns[centre + half - 2 : centre + half + 1]
        if max(left) >= CARD_SELECTED_EDGE and max(right) >= CARD_SELECTED_EDGE:
            selected.append(centre)
    return selected


def read_scout(png: bytes) -> ScoutView | None:
    """The opponent on screen, or None when this screenshot shows no opponent at all.

    Tapping 下一個 leaves the game on 正在搜尋對手 for a moment, and that screen
    has no digits where the panel would be, so a failed read is how the caller
    learns to keep waiting rather than a separate screen classifier.
    """
    image = open_frame(png)
    loot = _read_loot(image, ROW_BOUNDS, ink_mask) or _read_loot(
        image, DOUBLE_ROW_BOUNDS, _double_ink
    )
    if loot is None:
        return None
    view = ScoutView(loot=loot, can_skip=_orange_ratio(image, NEXT_BUTTON_BOX) >= BUTTON_ORANGE)
    logger.info(
        "Scouted gold=%d elixir=%d dark=%d skippable=%s",
        view.loot.gold,
        view.loot.elixir,
        view.loot.dark,
        view.can_skip,
    )
    return view


def read_builder_stock(png: bytes) -> VillageStock | None:
    """The builder base's storages, which are its first two rows and nothing else.

    **`read_stock` cannot be used there.** That village has no dark elixir, and
    its gems bar sits at exactly the y the dark row is read from — measured, a
    builder base holding 10 152 gems reports `dark=10152`, the gem count read as
    if it were dark elixir. A number that wrong travelling as a
    resource is how a limit ends up checked against a bar belonging to something
    else, so it is not read at all: `dark` comes back 0, and that village's
    `StorageCapacity` carries no dark ceiling either, so nothing compares them.
    """
    image = open_frame(png)
    gold, elixir = (
        _read_row(image, (STOCK_LEFT, top, STOCK_RIGHT, bottom), STOCK_DIGIT_TOLERANCE)
        for top, bottom in STOCK_ROW_BOUNDS[:2]
    )
    if gold is None or elixir is None:
        return None
    logger.info("Builder base holds gold=%d elixir=%d", gold, elixir)
    return VillageStock(gold=gold, elixir=elixir, dark=0)


def read_gems(png: bytes, world: World) -> int | None:
    """The gem count on this village's gems bar, or None where it does not read."""
    top, bottom = GEMS_ROWS[world]
    box = (GEMS_LEFT, top, STOCK_RIGHT, bottom)
    return _read_row(open_frame(png), box, STOCK_DIGIT_TOLERANCE)


def _white_share(image: Image.Image, y: int) -> float:
    """How much of the tooltip's width is white along one row."""
    data = image.crop((CAPACITY_EDGE_SPAN[0], y, CAPACITY_EDGE_SPAN[1], y + 1)).tobytes()
    white = sum(
        1
        for at in range(0, len(data), 3)
        if min(data[at : at + 3]) >= 225 and max(data[at : at + 3]) - min(data[at : at + 3]) <= 20
    )
    return white / (len(data) // 3)


def _tooltip_edge(image: Image.Image, y: int) -> bool:
    """Whether a tooltip's thin white top edge runs across near this row."""
    return any(
        _white_share(image, edge) >= CAPACITY_EDGE_WHITE
        and _white_share(image, edge + CAPACITY_UNDER) <= CAPACITY_UNDER_WHITE
        for edge in range(y - CAPACITY_EDGE_REACH, y + CAPACITY_EDGE_REACH + 1)
    )


def _pale_share(image: Image.Image, y: int) -> float:
    """How much of the pale tooltip's width is its panel colour along one row."""
    data = image.crop((PALE_SPAN[0], y, PALE_SPAN[1], y + 1)).tobytes()
    flat = sum(
        1
        for at in range(0, len(data), 3)
        if all(abs(data[at + k] - PALE_PANEL[k]) <= PALE_REACH for k in range(3))
    )
    return flat / (len(data) // 3)


def _pale_edge(image: Image.Image, row: int) -> bool:
    """Whether the home village's pale tooltip starts at this row's top."""
    top = PALE_TOPS[row]
    inside, outside = PALE_SHARES
    return (
        _pale_share(image, top + PALE_INSIDE) >= inside
        and _pale_share(image, top - PALE_OUTSIDE) <= outside
    )


def open_tooltip(png: bytes) -> int | None:
    """The row whose storage tooltip is open on this frame, or None with none open."""
    image = open_frame(png)
    return next(
        (
            row
            for row, edge in enumerate(CAPACITY_EDGES)
            if _pale_edge(image, row) or _tooltip_edge(image, edge)
        ),
        None,
    )


def storage_capacity(png: bytes, row: int) -> int | None:
    """What this row's tooltip says the storage holds, or None where none is open.

    `row` is the storage bar's own index down the corner, the same 0/1/2 the
    stock rows are read at. Tapping a bar drops the tooltip open under it, and
    opening and shutting it is the caller's; this only reads whatever is on the
    frame it is handed, in either village's look.

    None is the answer for a frame with no tooltip on it, which the caller wants
    rather than a guess: the village showing through where the panel would be is
    not a number, and a resource without a ceiling is simply left out of the
    comparison.
    """
    image = open_frame(png)
    if _pale_edge(image, row):
        (top, bottom), (left, right) = PALE_ROWS[row], PALE_X[row]
        mask = ink_mask(
            image.crop((left, top, right, bottom)),
            brightness=PALE_INK_BRIGHTNESS,
            saturation=STOCK_INK_SATURATION,
        )
    elif _tooltip_edge(image, CAPACITY_EDGES[row]):
        top, bottom = CAPACITY_ROWS[row]
        mask = ink_mask(
            image.crop((CAPACITY_X[0], top, CAPACITY_X[1], bottom)),
            saturation=STOCK_INK_SATURATION,
        )
    else:
        return None
    # The last number on the line, because everything before it is the label:
    # 最大儲存量 and its colon are cut away by the tolerance, and anything they
    # leave behind lands to the left of the capacity itself.
    found = split_numbers(mask, CAPACITY_TOLERANCE)
    return found[-1] if found else None


def read_stock(png: bytes) -> VillageStock | None:
    """The village's own storages, or None when this screenshot is not showing them.

    Anything other than the home village reads as None, as does a home village
    with a panel over the bars, so a caller is meant to treat it as "not now"
    rather than as an empty village. Three rows all resolving into digits is
    itself the evidence that the home screen is up.
    """
    image = open_frame(png)
    gold, elixir, dark = (
        _read_row(image, (left, top, STOCK_RIGHT, bottom), STOCK_DIGIT_TOLERANCE)
        for left, (top, bottom) in zip(
            (STOCK_LEFT, STOCK_LEFT, STOCK_DARK_LEFT), STOCK_ROW_BOUNDS, strict=True
        )
    )
    if gold is None or elixir is None or dark is None:
        return None
    stock = VillageStock(gold=gold, elixir=elixir, dark=dark)
    logger.info("Village holds gold=%d elixir=%d dark=%d", stock.gold, stock.elixir, stock.dark)
    return stock


# **The build panel's hero equipment tab draws the ores where the village draws
# its storages, slid left with the panel** (2026-11-25): shiny, glowy and starry
# on the gold, elixir and dark rows, in the same digits, and a tapped bar drops
# the translucent tooltip the builder base's storages draw. So the frame is slid
# back and read by the storages' own readers: every shift from 420 to 444 read
# all three ores on the tab's four frames, and 420 to 436 the builders' tab's
# storages, so the shift sits where both overlap. The tooltip under shiny starts
# 4 px lower than the builder base's (80, measured; glowy 142 and starry 205 sit
# where its own do), so its line is read that much lower too.
ORE_SHIFT = 432
ORE_EDGES = (80, 142, 205)
# Which tab is open is told by the shiny ore's blue gem at the end of the first
# bar: 0.509 of this box on every equipment tab frame, at most 0.065 on any
# other frame committed or recorded (`world_day_occluded`), where the builders'
# tab paints its gold coin.
ORE_ICON_BOX = (1095, 30, 1140, 65)
ORE_ICON_BLUE = 0.3


def _slid_back(image: Image.Image) -> Image.Image:
    """The frame moved right by `ORE_SHIFT`, so the equipment tab's bars stand where the storages do."""
    slid = Image.new("RGB", image.size)
    slid.paste(image, (ORE_SHIFT, 0))
    return slid


def ore_stock(png: bytes) -> OreStock | None:
    """The ores on the build panel's hero equipment tab, or None where that tab's three bars do not read."""
    image = open_frame(png)
    data = image.crop(ORE_ICON_BOX).tobytes()
    blue = sum(
        1
        for at in range(0, len(data), 3)
        if data[at + 2] > 200 and data[at] < 120 and data[at + 1] > 120
    )
    if blue / (len(data) // 3) < ORE_ICON_BLUE:
        return None
    slid = _slid_back(image)
    shiny, glowy, starry = (
        _read_row(slid, (STOCK_LEFT, top, STOCK_RIGHT, bottom), STOCK_DIGIT_TOLERANCE)
        for top, bottom in STOCK_ROW_BOUNDS
    )
    if shiny is None or glowy is None or starry is None:
        return None
    logger.info("Ores held shiny=%d glowy=%d starry=%d", shiny, glowy, starry)
    return OreStock(shiny=shiny, glowy=glowy, starry=starry)


def ore_capacity(png: bytes, row: int) -> int | None:
    """What this ore's tooltip says it holds when full, or None where it is not the one open; `row` 0 to 2, shiny first.

    The tooltip above has to be shut: glowy's bottom edge runs at 207, where
    starry's top would, over the dark gems bar, and its line read 12 807 there.
    """
    if ore_tooltip(png) != row:
        return None
    slid = _slid_back(open_frame(png))
    top, bottom = CAPACITY_ROWS[row]
    drop = ORE_EDGES[row] - CAPACITY_EDGES[row]
    mask = ink_mask(
        slid.crop((CAPACITY_X[0], top + drop, CAPACITY_X[1], bottom + drop)),
        saturation=STOCK_INK_SATURATION,
    )
    found = split_numbers(mask, CAPACITY_TOLERANCE)
    return found[-1] if found else None


def ore_tooltip(png: bytes) -> int | None:
    """The ore whose tooltip is open on this frame, shiny 0, or None with none open."""
    slid = _slid_back(open_frame(png))
    return next((row for row, edge in enumerate(ORE_EDGES) if _tooltip_edge(slid, edge)), None)
