---
name: dataset
description: >-
  Collect pictures for the user's Clash of Clans detector datasets with `ai_coc dataset`, nothing attacked: `dataset scout` searches home village opponent after opponent and keeps each fully drawn scout screen as a lossless PNG for a building detector, paying a search fee in gold each time; `dataset cards` opens the profile window's 我的個人資料 tab and keeps a clean 64x64 picture of every home village hero, troop, pet, spell, guardian and siege machine card, named from the newest village export, spending nothing. Covers when to run each, the gold floor for scouting, running it beside other sessions' work, how each run ends and what to report, how sure the card names are, and keeping the dataset folders safe. Use it when the user asks for scout frames, card pictures, a reference set for unit recognition, a dataset batch or more training images, or has said to collect them while the game is idle.
---

# Collecting the datasets

`ai_coc dataset` has one sub-command per kind of picture, and each run's result is files in the user's dataset folder plus a report of what was kept. Neither runs inside `takeover`: a batch is its own piece of work, started when the user asks for one.

**Nothing drives the game while the user is playing on the emulator or has said not to**, and a run that meets another device's login (`session_taken`) means nothing touches the emulator again until he says so (`AGENTS.md`'s Driving the game). Read `~/.ai_coc/state.json` before the first command, as `share-emulator`'s 開工先讀 `state.json` says.

From the main checkout every command is `uv run --no-sync ai_coc …` (`AGENTS.md`'s The loop runs the main checkout).

## The folders are the user's dataset

He keeps them off the C: drive, under `F:/Desktop/CoC-AI-Controller/data/` (git-ignored as `/data/`): `data/scout` for scout frames and `data/cards` for cards. Pass those as `--dir` unless he names another. Without `--dir` they go to `~/.ai_coc/dataset/scout/` and `~/.ai_coc/dataset/cards/`, which nothing culls. A missing folder is created.

Never delete, move or thin out what is in them, and never commit any of it or copy it into `tests/frames/`: scout frames show player and clan names, and a cards run keeps the frames its tiles came from, the top of the tab among them showing the user's own name and clan. The repository is public.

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
ai_coc dataset scout --dir F:/Desktop/CoC-AI-Controller/data/scout --count 200 --keep-gold <gold to leave> --yield --agent <name> --session <id> --mission "<what for>"
```

Send it to the background the way `share-emulator`'s 背景跑 says and wait on it with `ai_coc wait <run directory or --label> --for <seconds>`: the first frame comes after the search (17 s in the run measured on 2026-11-29) and each after it 2 to 5 s later, so a batch of 200 takes a quarter of an hour or more, and slower is normal.

`--yield` makes it background work, the way farming is: it waits until nothing holds the emulator, and a test, an upgrade or any other command that needs the screen borrows it rather than stopping it. A run lent out that way ends `stopped`; once the borrower gives the emulator back (`share-emulator`'s 借, 用完還), start it again with `--yield` and `--count` lowered by what it already saved. Leave `--yield` off only for a batch he asked to have now, ahead of other background work.

### How it ends and what to report

The answer prints the frames saved and where, the gold before and after with what the searches took, any battle a countdown forced (waited out with nothing deployed, so it cost only its fee and a few minutes) and any frame that would not write, then why it stopped. Report that in the user's language. `result.json` holds the same as fields (`outcome`, `saved`, `gold_before`, `gold_after`, `forced`, `unwritten`).

| `outcome`                                                                                                          | What it means                                                                                                | What next                                                                                                                                                                               |
| ------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `collected`                                                                                                        | `--count` frames kept                                                                                        | report                                                                                                                                                                                  |
| `gold_floor`                                                                                                       | the next search could take the gold under `--keep-gold`                                                      | report; more needs a lower floor or more gold. A drop in gold far beyond what its searches cost is a frame caught while the bars still counted up, which stopped it early: run it again |
| `gold_unread`                                                                                                      | a floor was set but the gold is not known: it never read, or a frame's did not before the first fee was seen | report; the storage bars may need `watch-and-fix`                                                                                                                                       |
| `stopped`                                                                                                          | `ai_coc stop`, or another command borrowed the emulator                                                      | after a loan, start it again as above; after a stop, report                                                                                                                             |
| `session_taken`                                                                                                    | another device logged in                                                                                     | report and drive nothing until he says so                                                                                                                                               |
| `on_night`                                                                                                         | the game was on the builder base                                                                             | `world --day`, then run again                                                                                                                                                           |
| `unwritable`                                                                                                       | the folder refused several frames in a row                                                                   | report the folder; nothing more is paid for                                                                                                                                             |
| `unreadable`, `no_opponent`, `no_attack_menu`, `server_loading`, `server_flapping`, `emulator_silent`, `game_left` | the search itself failed                                                                                     | report it; a repeated one is `watch-and-fix`'s                                                                                                                                          |

Each frame is named for its run's directory and its number in the run (`2026-11-29-153000-dataset-scout-0001.png`), and each has a `scout` line in `~/.ai_coc/runs.jsonl` with its path, the loot on offer and the village's own gold on that frame, which is how a frame's loot is found again without `logs/`.

## Unit cards (`dataset cards`)

The profile window's 我的個人資料 tab, on 家鄉, lists every home village unit as a small square card with its default portrait: no hero skins, in colour whether maxed or not, grey while locked. That makes it the one place showing every unit the way a battle's card row draws it, so it is the reference set for recognising cards. Super troops and event troops are not in the tab, so a run has none of them; their pictures have to come from somewhere else.

A run opens the window by the avatar the way `status` does, presses the 我的個人資料 tab and 家鄉 (the window reopens on whichever tab was last open), swipes the tab to its bottom and closes it with its X. It spends nothing and taps nothing else, works from either village, and takes about half a minute in the foreground; a slower run is normal. It claims the emulator like any command that touches the screen, so beside a running loop it borrows it (`share-emulator`'s 借, 用完還).

### Before the run

The names come from the newest saved village export, with levels: a card is named by its place in the tab's order (the game's tables give it: the barracks' troops, then the dark barracks', then the squad barracks'; spells likewise) and confirmed by the level its badge reads against the export's. So an export older than the village's latest upgrades or unlocks leaves those cards `unsure`. `ai_coc status --last` dates the newest export in its head line; when it predates upgrades that finished since, run `ai_coc status` (or `ai_coc export`) first.

### Running it

```
ai_coc dataset cards --dir F:/Desktop/CoC-AI-Controller/data/cards --agent <name> --session <id> --mission "<what for>"
```

Each run writes a folder of its own under `--dir`, named for its run directory: a PNG per card (`<section>-<NN>.png`, `section` being the export's name for it: `heroes`, `units`, `pets`, `spells`, `guardians`, `siege_machines`), the frames they were cut from (`frame-<N>.png`), and `manifest.json` with each card's section, file, data id, zh and en names, the level its badge read, whether it is locked, how sure its name is, and its source frame and box. A second run never touches the first one's folder.

### How it ends and what to report

The answer prints how many cards of each section were kept and where, how many are locked, each unlocked card whose name is not certain (its file, the unit its place names, the level its badge read), which export they were checked against, then why it stopped; `result.json` holds the same as fields, and the run's `end` line in `runs.jsonl` carries it. Report it in the user's language, with the folder.

A card's `certainty` is `certain` when its badge reads the level the export gives the unit at its place, `unsure` when it is named by its place alone (the badge did not read or disagreed, or the card is locked and has no badge), and `unknown` when no unit lines up with it. Locked cards are always `unsure` and are only counted; an unlocked card listed as not certain means the export is stale or its badge misread, so report those cards by name rather than calling the run clean.

| `outcome`                                  | What it means                                                           | What next                                                                                                              |
| ------------------------------------------ | ----------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `collected`                                | all six sections cut                                                    | report                                                                                                                 |
| `partial`                                  | some sections never stood whole on screen; `missing` names them         | report what was kept; run it again, and send frames of the tab to `watch-and-fix` if the same section is missing twice |
| `no_village`                               | the game was on no village to start from                                | `ai_coc launch`, or look at a frame first if the user may be playing                                                   |
| `window_shut`, `profile_shut`, `home_shut` | the window, its tab or 家鄉 did not show after its tap; nothing was cut | look at a frame (`ai_coc capture`): a popup over the village, or the user mid-game                                     |
| `no_bottom`, `lost_scroll`                 | the swipes never reached the bottom, or two frames would not line up    | run it again with `--debug` and look at the `cards` frames; a repeat is `watch-and-fix`'s                              |
| `unwritable`                               | the folder refused the files                                            | report the folder                                                                                                      |
