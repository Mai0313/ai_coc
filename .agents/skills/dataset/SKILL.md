---
name: dataset
description: >-
  Collect and label pictures for the user's Clash of Clans detector datasets: every `attack` keeps pre-deployment opening frames of both villages and both builder base stages with a `worlds.tsv` while the settings file's `battle_screens` is set (`attack --screens` for another folder); `dataset scout` keeps home village scout screens, for buildings or labelled real battle cards, at a gold search fee; `dataset icons`, `dataset buildings` and `dataset bubbles` cut every battle card, building, wall, trap, obstacle, decoration, village ground and overhead bubble from the installed game's files; `ai_coc lattice` fits the home village's tile lattice on stored frames offline, for labels. Covers when to run each, folder naming, the gold floor, changing the army, what to report and keeping the folders safe. Use it for scout or opening frames, card, building or bubble pictures, backgrounds, a dataset batch, more training images or tile lattice labels, or when the game updated or a unit's picture is missing.
---

# Collecting the datasets

`ai_coc dataset` has one sub-command per standalone kind of picture (`scout`, `icons`, `buildings`, `bubbles`), `ai_coc attack` collects pre-deployment opening frames on both villages during normal farming while `data/config.json`'s `battle_screens` is set, and `ai_coc lattice` reads the home village frames back for tile lattice labels. Standalone `dataset` runs stay outside `takeover`, started when their When below says; the attack frames ride on every `attack` run, `takeover`'s included, with no flag (`takeover`'s `references/farming.md`).

**Nothing drives the game while the user says he is playing, is seen playing on the emulator, another app is in front there, or he has said not to**, and a run that meets another device's login (`session_taken`) means nothing touches the emulator again until he says so (`AGENTS.md`'s Driving the game). Read `~/.ai_coc/state.json` before the first command, as `share-emulator`'s 開工先讀 `state.json` says.

From the main checkout every command is `uv run --no-sync ai_coc …` (`AGENTS.md`'s The loop runs the main checkout).

## The folders are the user's dataset

All training data lives in his `coc-vision` repository, which trains the models ai_coc only uses (his decision, 2026-11-30): each scout batch goes to a new folder of its own under `F:/Desktop/coc-vision/data/coc/raw/screens/`, named `<YYYYMMDD>_scout_<content>` (`20261201_scout_armies`), and the attack frames go beside them as `<YYYYMMDD>_attack_farming`, one folder per day, which `attack` names itself from `battle_screens` (set to that `screens/` folder on his machine); card pictures go to `F:/Desktop/coc-vision/data/coc/raw/art/icons`, building pictures to `F:/Desktop/coc-vision/data/coc/raw/art/buildings` and overhead bubbles to `F:/Desktop/coc-vision/data/coc/raw/art/bubbles`, where `dataset icons`, `dataset buildings` and `dataset bubbles` each write a folder per game version. coc-vision's README (Data Format) says what every folder under `data/coc/` holds; its dataset lists name frames by path, so a frame stays where it landed and a folder already referenced by a coc-vision dataset is never written to again (start a new folder instead). Pass those as `--dir` unless he names another: every `dataset` command refuses to run without `--dir`, so nothing of the dataset lands in `~/.ai_coc`, and nothing culls the folders. A missing folder is created.

Never delete, move or thin out what is in them, and never commit any of it or copy it into `tests/frames/`: scout and attack frames show player and clan names, and the card, building and bubble pictures are the game's own art. The repository is public.

## Battle opening frames during farming (`battle_screens`)

While `data/config.json`'s `battle_screens` names a folder, every `ai_coc attack` keeps the pre-deployment battle opening frame of every battle it plays in `<battle_screens>/<YYYYMMDD>_attack_farming/`, dated the local day the run starts, whole at 1600x900 and lossless, at zero extra screenshots, gold or time. A fresh install leaves it null and keeps nothing; it is independent of `--debug`, `--shot-every` and `frames/opening.png`. `attack --screens <dir>` overrides it for one run and writes into `<dir>` as given, which is how a run is pointed at another folder; nothing else needs the flag.

### When to use it instead of `dataset scout`

- **The attack frames come by themselves** whenever normal farming (`attack --repeat` or `takeover`) runs with `battle_screens` set: they cover the home village (before the first drop, after zooming out and centring) and the builder base Stage 1 (after zooming out and centring) and Stage 2 (right after zooming out, before any preselected machine is sent).
- **Use `dataset scout`** when you need many home village scout screens quickly without attacking, or when you are swapping armies to collect labelled real battle cards (`armies.json`); it is home village only and pays a gold search fee per opponent.

### Folder, `worlds.tsv` and records

- **Day and night share one folder**: each frame is saved as `<run directory>-<NNNN>.png` with an exclusive write (never overwriting an existing file), and `attack` appends its entry to a sibling `worlds.tsv` (UTF-8 LF, no header, `<stem>\t<day|night>`) so downstream loaders know which village each frame came from; if updating `worlds.tsv` fails, the newly written PNG is deleted so no untagged orphan frame is left behind.
- **Never append to a folder already referenced by a coc-vision dataset**: a past day's folder is never written again, since the date moves on; if today's `<YYYYMMDD>_attack_farming` is frozen into a dataset list, give the rest of today's `attack` runs `--screens` with a new folder beside it.
- **Safe beside farming**: a frame that fails to write logs a warning and increments `unwritten` without interrupting the battle or series. Each kept frame writes a `screen` event (`frame`, `world`, `stage`) to `~/.ai_coc/runs.jsonl`, and `attack` prints the saved count summary (and records `screens` in `result.json`).

## Tile lattice labels on stored frames (`ai_coc lattice`)

`ai_coc lattice <frames or folders>` fits the home village tile lattice off the red line over frames already on disk. That fit is kept only as this offline labeller: battles and `draw --only lattice` read coc-vision's field model instead, and a retrain after a game update needs labels that do not come from the model itself (the user, 2026-12-09). It touches no emulator and claims nothing, so it runs beside farming. A folder is walked to every depth, so `battle_screens` itself or one day folder both work; a frame its folder's `worlds.tsv` files under the builder base comes out `night` unread, one no `worlds.tsv` names (the scout folders have none) is read as a home village frame, and a file that does not open as a 1600x900 picture comes out `unreadable` without stopping the rest.

Per frame it reports facts and no verdict: `fitted` with the period, how the period and each line 0 were settled (`period_by`, `anchor_i`, `anchor_j`), the red line's outermost lines and the pixel corners of the 50-tile map and the 44-tile buildable square, off-frame ones included; or the gap that left it unfitted (`little_line`, `no_period`, `open_period`, `short_line`); and either way what the fit measured: run pixels, the candidate periods it weighed, the share of run pixels on a line and their RMS distance, and how many places line 0 had each way. More than one place means line 0 came from the lawn's edge and its numbering can be a tile or two out though the lines hold. Where to set a bar on these is for whoever trains, in the `coc-vision` repository. The text is a count per outcome and a line a frame; `result.json` holds every number (`frames[].fit`, the corners under `fit.found.map` and `fit.found.buildable`).

`--draw` keeps each fitted frame's lattice drawn in the run's own `frames/`, about 3 MB a frame, so drawing a whole root takes gigabytes: draw a day folder or a sample to look at, and delete those frames once looked at. Nothing is ever written beside the frames read. On 2026-12-05 a frame took about half a second, drawing included; slower is normal.

## Scout frames (`dataset scout`)

A frame is an opponent's scout screen once the loot panel has finished painting, the same moment the attack loop would weigh that opponent, kept whole at 1600x900 and lossless.

### When

Run a batch when the user asks for one, with the count he gives, or when he has said to collect while the game is idle and it is: no farm run or takeover step wanting the emulator, nothing he asked for waiting. More frames later is simply another batch.

**One background loop at a time.** When that file shows another session's `--yield` run on the emulator (`yields` true), a loan whose `ended` is null, or a `watch` with `farms` true, start no batch, not even the `world --day` before it: two yielding loops take the emulator in turns between their commands, and each one's `world --day` or `--night` sends the other's next command to the wrong village. Say who is running what (`caller`, `command`) and leave the batch until that run has ended, or until the user, or the session that started it, stops it for the batch. A run of your own farm subagent (your session id with `-farm` on the end) is yours to stop first.

### Before the run

- **The home village only.** `ai_coc world` says which village the game is on; `ai_coc world --day` sails there, since `dataset scout` never sails and answers `on_night` on the builder base.
- **Every 下一個 is a search fee in gold**: 1,800 at town hall 19 (2026-11), so a batch of 200 costs about 360,000. If upgrades are due before he will be back, see what they need (`ai_coc status --last` reads the newest export without the emulator) and pass `--keep-gold` with enough to leave for them, or the floor he named. The run then stops before any search that could take the gold under it, leaving room for the opponents with unreadable loot that a search skips by itself, each another fee, so it ends a few fees above the floor. It learns the fee from the first search, which is therefore judged on the gold alone and can end under the floor.

### Running it

```
ai_coc dataset scout --dir F:/Desktop/coc-vision/data/coc/raw/screens/<YYYYMMDD>_scout_<content> --count 200 --keep-gold <gold to leave> --yield --agent <name> --session <id> --mission "<what for>"
```

Send it to the background the way `share-emulator`'s 背景跑 says and wait on it with `ai_coc wait <run directory or --label> --for <seconds>`: the first frame comes after the search (17 s in the run measured on 2026-11-29) and each after it 2 to 5 s later, so a batch of 200 takes a quarter of an hour or more, and slower is normal.

`--yield` makes it background work, the way farming is: it waits until nothing holds the emulator, and a test, an upgrade or any other command that needs the screen borrows it rather than stopping it. A run lent out that way ends `stopped`; once the borrower gives the emulator back (`share-emulator`'s 借, 用完還), start it again with `--yield` and `--count` lowered by what it already saved. Leave `--yield` off only for a batch he asked to have now, ahead of other background work.

### How it ends and what to report

The answer prints the frames saved and where, the gold before and after with what the searches took, any battle a countdown forced (waited out with nothing deployed, so it cost only its fee and a few minutes), any frame that would not write, and a line when it left a search and no village came back, then why it stopped. Report that in the user's language. `result.json` holds the same as fields (`outcome`, `saved`, `gold_before`, `gold_after`, `forced`, `unwritten`, `stranded`). With `stranded` true the game may still be on a scout screen, whose countdown starts a battle with nothing deployed: take a frame with `ai_coc capture`, send it with the report, and treat a repeat as `watch-and-fix`'s.

| `outcome`                                                                                                          | What it means                                                                                                | What next                                                   |
| ------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------- |
| `collected`                                                                                                        | `--count` frames kept                                                                                        | report                                                      |
| `gold_floor`                                                                                                       | the next search could take the gold under `--keep-gold`                                                      | report; more needs a lower floor or more gold               |
| `gold_unread`                                                                                                      | a floor was set but the gold is not known: it never read, or a frame's did not before the first fee was seen | report; the storage bars may need `watch-and-fix`           |
| `stopped`                                                                                                          | `ai_coc stop`, or another command borrowed the emulator                                                      | after a loan, start it again as above; after a stop, report |
| `session_taken`                                                                                                    | another device logged in                                                                                     | report and drive nothing until he says so                   |
| `on_night`                                                                                                         | the game was on the builder base                                                                             | `world --day`, then run again                               |
| `unwritable`                                                                                                       | the folder refused several frames in a row                                                                   | report the folder; nothing more is paid for                 |
| `unreadable`, `no_opponent`, `no_attack_menu`, `server_loading`, `server_flapping`, `emulator_silent`, `game_left` | the search itself failed                                                                                     | report it; a repeated one is `watch-and-fix`'s              |

Each frame is named for its run's directory and its number in the run (`2026-11-29-153000-dataset-scout-0001.png`), and each has a `scout` line in `~/.ai_coc/runs.jsonl` with its path, the loot on offer and the village's own gold on that frame, which is how a frame's loot is found again without `logs/`.

## Real battle cards with known labels (changing the army)

The scout screen draws the army's own card row along its bottom, so scouting with an army the agent chose gives real card-row pictures of units the user does not normally bring, each card labelled for free by that choice. Every search of one army shows the same row, so one `dataset scout --count 3` per army is enough, about 5,000 gold per army. Each frame has to stay traceable to the army it shows: a `--label` per army puts the army's name into every frame's file name, and the report lists which units each label held, with counts, which also go into an `armies.json` beside the frames (as in `raw/screens/20261201_scout_armies/`). Cutting and labelling the cards is the `coc-vision` repository's job, not ai_coc's; the frames of 2026-11-30 are its battle card exam, under `F:/Desktop/coc-vision/data/coc/eval/battle_cards/frames`, and those of 2026-12-01 are training data under `raw/screens/20261201_scout_armies/`.

**The army is put back exactly afterwards**, because the farming loop plays whatever army is set: picture 我的軍隊 before changing anything, note every troop, spell and siege machine with its count, and check the restored window against that picture. Heroes and their equipment are left alone.

What the army window does (measured 2026-11-30):

- 戰鬥 (105, 830), then 尋找對戰目標 (245, 665), opens 我的軍隊 without searching. Tapping its troop box (about (1000, 300)), spell box (about (1100, 530)) or siege machine box (about (1480, 520)) opens that kind's list along the bottom of the screen.
- A card in the list adds one unit; the red minus on the first card in the box above removes one: in the troop box at about (796, 263), and with the spell or siege list open the window shifts up, putting the minus at about (796, 335) for spells and (1369, 335) for siege machines. A tap above a list closes it, a tap on another box while a list is open only closes the list too, and a list scrolls sideways by a swipe along its bottom edge (y about 862). A box's trash can asks 移除部隊？ with a green 確定 that `tap` refuses, so units come out one minus at a time. The window's red X at (1545, 80) closes it once no list is open. A change takes effect at once and editing costs nothing, but the first search after it charges the new army's training elixir and dark elixir (measured 2026-12-01); a `dataset scout --keep-gold` run then ended `gold_unread` after one frame once, since the storages moved under it, and running it again went through.
- A card's (i) opens that unit's info window, which also holds an upgrade button; its X is at (1413, 68).

What the frames show:

- The scout screen's row reads troops, then the siege machine, then heroes, then spells, about 121 px apart, and holds 12 cards on screen.
- With several siege machines in the army the row shows only the first one's picture, and the siege card shows no count, so bring one per army.
- A boosted super troop's card (red, with a gold frame) is drawn but not found by ai_coc's card row reader (`card_groups`): the Rocket Balloon at x about 1405 on `2026-11-30-011943-dataset-scout-army3-0001.png`.
- A hero being upgraded cannot be brought.

Six armies of up to 12 units covered every home village troop (43), all 18 spells, 5 of the 9 siege machines, 4 heroes and 1 super troop on 2026-11-30; the siege machines, one per army, are what takes the most armies. On 2026-12-01 nine armies of five troops, one siege machine and two spells beside the four heroes covered all 43 troops, all 18 spells and all 9 siege machines.

## Card pictures (`dataset icons`)

Every troop, spell and hero row in the game's tables names the icon its battle card shows, drawn in the game's own sprite file `sc/ui.sc`. `dataset icons` reads that file and its textures out of the asset pack on the emulator, the way `ai_coc gamedata` reads the tables, and draws each icon at the game's own size (about 170 px) on a transparent background, the card's frame, count and level left off. It touches no screen and takes no claim, so it runs beside a loop without borrowing it, from either village and while the game is closed, as long as the emulator is up. It takes about two minutes, most of it reading the pack.

### When

After a game update (the installed version has no folder under `--dir` yet), when a unit or an event troop the user needs has no picture, or when he asks for the card set. A run on a version already done replaces that version's folder whole, so there is no reason to run it twice for one version.

### Running it

```
ai_coc dataset icons --dir F:/Desktop/coc-vision/data/coc/raw/art/icons --agent <name> --session <id> --mission "<what for>"
```

It writes `<dir>/<game version>/day/{troops,super_troops,spells,siege_machines,heroes,event}/` and `night/{troops,heroes}/`, one PNG per card named for its English name (`Barbarian.png`, `Barbarian_King_ability.png` beside its hero), and `manifest.json` listing each file's village, folder, internal, English and Chinese names, data id and the export that drew it, and `overview.png`, every picture of the run on one sheet, a block per village and folder. Squads are in `troops`, as the everyday troops they are; `event` holds the troops and spells the game fields only during an event. Pets and guardians have no battle card and are left out.

### How it ends and what to report

The answer prints how many pictures went into each village and folder and where, the overview's path, any card whose icon the file could not draw, then why it stopped; `result.json` holds the same as fields. Report it in the user's language with the folder, and send him the overview, which is the picture to show him, rather than a sheet of your own.

| `outcome`      | What it means                                                                                            | What next                                                                                         |
| -------------- | -------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| `collected`    | the version's folder was written                                                                         | report; a card listed as not drawn means the game moved that icon, which `game-update` looks into |
| `stale_tables` | the installed version's tables could not be read, so nothing could be named                              | `ai_coc gamedata --refresh`; if that fails too, the tables reader needs `game-update`             |
| `no_icons`     | the asset pack holds no `sc/ui.sc` or one of its textures, or not one icon the tables name draws from it | the game moved its sprites: `game-update`                                                         |
| `unwritable`   | the folder refused the files; the version's old folder is untouched                                      | report the folder                                                                                 |

A crash naming an SC file or a texture format means the game changed its sprite format, which is `game-update`'s too.

## Building pictures (`dataset buildings`)

Every building, wall and trap row in the game's tables names, level by level, the export its map sprite is drawn from in `sc/buildings.sc` or `sc/buildings2.sc`; obstacles and the free sceneries' grounds are named the same way, and the decorations are whatever else `sc/decos.sc` and `sc/decos2.sc` hold. `dataset buildings` reads those files and their textures off the asset pack, as `dataset icons` does, and draws each at the game's own scale on a transparent background the way a village shows it: on its ground pad where that pad is in colour (an Army Camp's ring of stones, a Town Hall's lava), with the archers, wizards and other figures a tower carries standing on it, and the gear-up lever and the outlines a player sees while moving a building left off. It touches no screen and takes no claim, so it runs beside a loop without borrowing it, from either village and while the game is closed, as long as the emulator is up. It takes three to five minutes and writes about 5,700 pictures (230 MB) for 19.32.4, nearly 700 of them the Crafting Station's defences.

### When

After a game update (the installed version has no folder under `--dir` yet), or when the user wants building pictures or backgrounds for the detector's synthetic screens. A run on a version already done replaces that version's folder whole.

### Running it

```
ai_coc dataset buildings --dir F:/Desktop/coc-vision/data/coc/raw/art/buildings --agent <name> --session <id> --mission "<what for>"
```

It writes `<dir>/<game version>/{day,night}/{building,wall,trap,obstacle,decoration,ground}/<name>/<class>__<variant>.png`. A class is one look: the levels that draw alike in both modes share one, named with the levels it covers (`Cannon_7-8`), never across a level that drew nothing, and the builder base's own rows get their own night classes even where they reuse home village art. A building's variants are the 16 turret directions where it has a turret (`turret00` to `turret15`), `empty`, `half` and `full` where it has a resource fill, `base` otherwise, and the same again prefixed for each other look the level has: `alt_` for the alternate mode, a Spell Tower's spell (`rage_`, `poison_`, `invisibility_`), a Revenge Tower's tier (`tier1_`, the dormant tower a scout screen shows, to `tier4_`), and each level of every crafted defence on the Crafting Station (`hook_tower_1_` and so on); a Builder's Hut also has `builder_out`, the hut without its turret that real villages show. A wall's are its pieces (`post`, `link1`, `link2`, `link3`, `corner*`). The class names and level ranges stay as the bare exports group them, whatever is drawn on or beside them, since the detector's exam labels name them. `manifest.json` lists each picture's village, kind, internal, English and Chinese names, data id, class, level range, variant, footprint in tiles, anchor (the pixel of the footprint's back corner, which is the export's origin) and export, with the game version and `tile_units`, the file units one tile spans across; `overview.png` shows the first picture of every class, a block per village and kind. Only `building` is meant as a detector's classes; the other kinds are clutter and backgrounds.

### How it ends and what to report

The answer prints how many classes and pictures went into each village and kind and where, the overview's path, the exports the tables name that drew nothing and the sprite files that would not read, then why it stopped; `result.json` holds the same as fields. Report it in the user's language with the folder, the class count per village, and send him the overview. A scenery whose file is a download the pack does not hold is left out without a word, since the pack holds only the free sceneries.

| `outcome`      | What it means                                                                                          | What next                                                                                    |
| -------------- | ------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------- |
| `collected`    | the version's folder was written                                                                       | report; exports listed as not drawn mean the game moved them, which `game-update` looks into |
| `stale_tables` | the installed version's tables could not be read, so nothing could be named                            | `ai_coc gamedata --refresh`; if that fails too, the tables reader needs `game-update`        |
| `no_art`       | the asset pack holds none of the sprite files the tables name with all their textures, or nothing drew | the game moved its sprites: `game-update`                                                    |
| `unwritable`   | the folder refused the files; the version's old folder is untouched                                    | report the folder                                                                            |

## Overhead bubbles (`dataset bubbles`)

Collectors, the Treasury, the Helper Hut, the Clock Tower, the Builder Base Elixir Cart, the village boat, event buildings, active upgrades/training bars and buildings with notices or text balloons all float overhead bubbles drawn from `sc/ui.sc`, `sc/ui_bb2.sc` and `sc/medal_event_supertroop.sc`. `dataset bubbles` reads `assets/logic/resources.csv` plus those sprite files and their `.sctx` textures out of the asset pack in one scan, and draws all 45 assembled overhead bubbles at the game's own scale on a transparent background across six kinds (`collector`, `marker`, `notice`, `event`, `bar`, `text_bubble`): 16 normal and full resource bubbles named by `resources.csv` (including Sour Elixir) plus 29 fixed UI bubbles (the three boat states with the right notice layers hidden, animated bubbles and progress bars drawn at the midpoint of their peak-element frames, and optional medal event bubbles recorded as missing without failing the run if absent in a future version). It touches no screen and takes no claim, so it runs beside a loop without borrowing it, from either village and while the game is closed, as long as the emulator is up.

### When

After a game update (the installed version has no folder under `--dir` yet), or when the user wants overhead bubble sprites for synthetic village screens or detector clutter. A run on a version already done replaces that version's folder whole.

### Running it

```
ai_coc dataset bubbles --dir F:/Desktop/coc-vision/data/coc/raw/art/bubbles --agent <name> --session <id> --mission "<what for>"
```

It writes `<dir>/<game version>/{day,night,shared}/{collector,marker,notice,event,bar,text_bubble}/<stem>.png`, `manifest.json` listing each bubble's file, village (`day`, `night`, `shared`), kind (`collector`, `marker`, `notice`, `event`, `bar`, `text_bubble`), `class_id`, internal, English and Chinese names, `full` flag, sprite file, export, hidden layers, export origin `anchor` and `size`, and `overview.png`, every picture of the run on one sheet.

### How it ends and what to report

The answer prints how many pictures went into each village and kind and where, the overview's path, any export that drew nothing and any sprite file that would not read, then why it stopped; `result.json` holds the same as fields. Report it in the user's language with the folder and send him the overview.

| `outcome`      | What it means                                                                             | What next                                                                                    |
| -------------- | ----------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| `collected`    | the version's folder was written                                                          | report; exports listed as not drawn mean the game moved them, which `game-update` looks into |
| `stale_tables` | the installed version's tables could not be read, so nothing could be named               | `ai_coc gamedata --refresh`; if that fails too, the tables reader needs `game-update`        |
| `no_bubbles`   | the asset pack holds neither sprite file with all its textures, or nothing drew from them | the game moved its sprites: `game-update`                                                    |
| `unwritable`   | the folder refused the files; the version's old folder is untouched                       | report the folder                                                                            |
