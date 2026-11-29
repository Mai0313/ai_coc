---
name: scout-frames
description: >-
  Collect a batch of Clash of Clans home village scout screens with `ai_coc scout`, which searches opponent after opponent, keeps each one's fully drawn scout screen as a lossless PNG and presses 下一個, never attacking, for the user's building-detector dataset. Covers when to run a batch, the gold every search costs and the floor to keep, running it in the background beside other sessions' work, how a run ends and what to report, and keeping the dataset folder safe. Use it when the user asks for scout frames, a dataset batch or more training images, or has said to collect them while the game is idle.
---

# Collecting scout frames

The result is a batch of scout frames in the user's dataset folder, the gold the searches took, and a report of both; the emulator ends up back with whoever had it. A frame is an opponent's scout screen once the loot panel has finished painting, the same moment the attack loop would weigh that opponent, kept whole at 1600x900 and lossless.

## When

Run a batch when the user asks for one, with the count he gives, or when he has said to collect while the game is idle and it is: no farm run or takeover step wanting the emulator, nothing he asked for waiting. More frames later is simply another batch.

**Nothing drives the game while the user is playing on the emulator or has said not to**, and a run that meets another device's login (`session_taken`) means nothing touches the emulator again until he says so (`AGENTS.md`'s Driving the game). Read `~/.ai_coc/state.json` before the first command, as `share-emulator`'s 開工先讀 `state.json` says.

**One background loop at a time.** When that file shows another session's `--yield` run on the emulator (`yields` true), a loan whose `ended` is null, or a `watch` with `farms` true, start no batch, not even the `world --day` before it: two yielding loops take the emulator in turns between their commands, and each one's `world --day` or `--night` sends the other's next command to the wrong village. Say who is running what (`caller`, `command`) and leave the batch until that run has ended, or until the user, or the session that started it, stops it for the batch. A run of your own farm subagent (your session id with `-farm` on the end) is yours to stop first.

## Before the run

- **The home village only.** `ai_coc world` says which village the game is on; `ai_coc world --day` sails there, since `scout` never sails and answers `on_night` on the builder base.
- **Every 下一個 is a search fee in gold**: 1,800 at town hall 19 (2026-11), so a batch of 200 costs about 360,000. If upgrades are due before he will be back, see what they need (`ai_coc status --last` reads the newest export without the emulator) and pass `--keep-gold` with enough to leave for them, or the floor he named. The run then stops before any search that could take the gold under it, leaving room for the opponents with unreadable loot that a search skips by itself, each another fee, so it ends a few fees above the floor. It learns the fee from the first search, which is therefore judged on the gold alone and can end under the floor.
- **The folder** is `--dir`. The user keeps his dataset off the C: drive, in `F:/Desktop/CoC-AI-Controller/data/scout` (git-ignored under `/data/`), so pass that unless he names another. Without `--dir` the frames go to `~/.ai_coc/dataset/scout/`. A missing folder is created.

## Running it

```
ai_coc scout --dir F:/Desktop/CoC-AI-Controller/data/scout --count 200 --keep-gold <gold to leave> --yield --agent <name> --session <id> --mission "<what for>"
```

From the main checkout it is `uv run --no-sync ai_coc scout …` (`AGENTS.md`'s The loop runs the main checkout). Send it to the background the way `share-emulator`'s 背景跑 says and wait on it with `ai_coc wait <run directory or --label> --for <seconds>`: the first frame comes after the search (17 s in the run measured on 2026-11-29) and each after it 2 to 5 s later, so a batch of 200 takes a quarter of an hour or more, and slower is normal.

`--yield` makes it background work, the way farming is: it waits until nothing holds the emulator, and a test, an upgrade or any other command that needs the screen borrows it rather than stopping it. A run lent out that way ends `stopped`; once the borrower gives the emulator back (`share-emulator`'s 借, 用完還), start it again with `--yield` and `--count` lowered by what it already saved. Leave `--yield` off only for a batch he asked to have now, ahead of other background work.

## How it ends and what to report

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

## The folder is the user's dataset

Never delete, move or thin out its frames, and never commit one or copy one into `tests/frames/`: they show player and clan names, and the repository is public. Each frame is named for its run's directory and its number in the run (`2026-11-29-153000-scout-0001.png`), and each has a `scout` line in `~/.ai_coc/runs.jsonl` with its path, the loot on offer and the village's own gold on that frame, which is how a frame's loot is found again without `logs/`.
