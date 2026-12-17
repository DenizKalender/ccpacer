# ccpacer

Use your weekly Claude limit before it resets.

Most usage tools warn you before you run out. ccpacer covers the opposite: the capacity you paid for and never used, which disappears at the weekly reset. It reads your real limits from Claude Code while you work, checks them a few times a day and reminds you when you fall behind, says so when you're on pace, and stays quiet otherwise.

Status: 0.1, macOS only.

## Install

Needs macOS 13 or later, Claude Code 2.1.80 or later and a Claude subscription. In Claude Code:

```
/plugin marketplace add DenizKalender/ccpacer
/plugin install ccpacer@ccpacer
```

Start a new session. Claude offers the setup once; or run `/ccpacer:setup`. It installs Apple's free developer tools first if they're missing.

**Before installing anything, let your own Claude check it.** Paste this:

> Read every file in this repo completely. Tell me in a few lines what it reads, writes, runs and sends over the network, and whether anything goes beyond reminding me about my Claude usage.

The whole plugin is one Python file with no dependencies, small enough to read in one go. That is on purpose.

## What this does

- **Reads** the timestamps (not the text) of your Claude Code prompts in `~/.claude/history.jsonl`, to learn your usual hours.
- **Reads** your weekly and 5-hour limits from the numbers Claude Code passes to its status line, its only data source: it sends no messages of its own. Usage from claude.ai or the apps shows up at your next Claude Code reply. Idle sessions pass old numbers, so a reading lower than the last one in the same window is ignored.
- **Writes** only its own files: `~/.config/ccpacer/` (settings), `~/.local/state/ccpacer/` (readings, log), `~/.local/share/ccpacer/` (a copy of the script), the menu bar app in `~/Applications/ccpacer.app`, and two launchd files in `~/Library/LaunchAgents/`: `local.ccpacer.check.plist` (the checks) and `local.ccpacer.app.plist` (starts the menu bar app at login).
- **Sends** nothing over the network. Reminders are Mac banners.
- **Never** reads your chats, tokens or credentials, and never changes your Claude settings or scheduled tasks.

## Where you see it

- **Claude Code status line:** session and week percent, each in its colour, with time left, then sessions a day to finish 12 hours before the reset: `♛ ⏳ 50% · 3.7h  🗓 14% · 5.9d · 1.2 sessions/day`. Setup adds it to `~/.claude/settings.json` with your OK and keeps any status line you already had in front. It also gives ccpacer fresh readings for free while you work.
- **Mac menu bar app** (macOS 13+): a 10-slice pie and the weekly percent. Click for a short message in your voice, then two bars: hourglass for the session and calendar for the week, each with its percent and time left. An Advanced submenu holds the details (reset times, last reading, session size) and the Frequency (mode) and Voice switches. Setup compiles it on your Mac from `plugins/ccpacer/scripts/ccpacer-bar.swift` (needs Apple's free developer tools, which Homebrew already installs) and starts it at every login; `python3 plugins/ccpacer/scripts/ccpacer.py app` rebuilds it. The pie's colour:
  - blue: finished, or on course to run out more than 2 days before the reset
  - green: on course to run out between 12 hours and 2 days before the reset (12 free hours, for sleep)
  - yellow: behind that line; gentle reminders, half as often as orange
  - orange: the budget left needs half or more of the sessions you still have room for; reminders at your Frequency's pace
  - red: the week can't be used up anymore
  - the session bar uses the same colours, from the pace needed to use the rest before its 5-hour reset: green up to 25% an hour (20% is even), yellow up to 40%, orange up to 60%, red beyond; blue when it will run out early
- **Codex:** if you use the Codex CLI, its 5-hour and weekly limits show under Claude's, in the same colours, read from Codex's own session logs (`~/.codex/sessions`). Nothing about Codex shows unless you used it this week; there are no Codex nudges yet.
- **Nudges:** a Mac banner from the menu bar app (macOS asks once to allow it), or a plain macOS banner without the app.

"Sessions to go" means full 5-hour sessions still needed to use the rest of the week, measured from your own usage (10% of the week per session until measured).

## Commands

- `/ccpacer:setup`: answer or change the questions.
- `/ccpacer:status`: weekly usage, reset time, sessions needed.
- `/ccpacer:test`: send a test banner.

From a terminal: `python3 plugins/ccpacer/scripts/ccpacer.py --help`.

## Limits you should know

- The usage reading comes from the `rate_limits` Claude Code passes to its status line. A Claude Code update could change it.
- Readings only happen while you use Claude Code. In between, the last reading is used, and you're told when it gets old.
- Claude.ai web and app usage counts toward the same limits and shows up at the next reading.
- Needs a Claude subscription (Pro, Max, Team). API key users have no weekly limit to track.
- macOS only for now.

## How often

| | Easy | Normal (default) | Heavy |
|---|---|---|---|
| Reminders a day, at most | 1 | 3 | 6 |
| Hours between "behind" reminders (more than 2 days, 1 to 2 days, under 1 day left) | 24, 24, 24 | 24, 12, 3 | 12, 6, 2 |
| "Good job" a week, besides finishing | 1 | 3 | 7 |
| Away nudge after | 4 days | 3 days | 2 days |

No "behind" reminders on the first day of a week, and at most one banner per check.

Two more: **Last call** stays quiet until the final 24 hours, then behaves like Heavy. **Silent** sends nothing; the menu bar and status line still show everything. Switch modes from the menu bar or `ccpacer.py set mode <name>`.

"Finished" (98% or more), "can't use it all", "reset moved" and the weekly recap ("Last week: 97%, 3 weeks in a row above 90%") come at most once a week and don't count toward the daily limit. Any of these settings can be set on its own on top of a mode (`configure --json`); `configure --unset <key>` goes back to the mode's value.

## Voices

Reminders come in a voice, switchable from the menu bar or with `set voice <name>`:

- `direct` (default): "Behind pace: 81% used, 20 hours to reset (tonight 11pm). 2 sessions needed today."
- `steward` ♛: "Sire, coins gather dust in the vault: 81% spent..."
- `coach` 🏅: "Final stretch: 81% used, 20 hours left (tonight 11pm). 2 sessions today and it's done."
- `butler` 🎩: "If I may: 20 hours remain (tonight 11pm) and 81% is used. 2 sessions today would finish it."
- `captain` 🚀: "Captain, final approach: 81% used, 20 hours left (tonight 11pm). 2 sessions today would burn the rest."
- `zen` 🌿: "20 hours remain (tonight 11pm). 81% used. 2 sessions today, then rest."

Your name appears in about one message in three. The main messages have several wordings each and rotate, so the same sentence doesn't come twice in a row. The built-in voices live in `plugins/ccpacer/scripts/voices.json`. Setup can write you your own voice; it lives in `~/.config/ccpacer/voices/`, and any message can be a list of wordings.

## Uninstall

`python3 ~/.local/share/ccpacer/ccpacer.py uninstall` removes the schedule. Add `--purge` to delete settings and history too. Then `/plugin uninstall ccpacer`.

## License

MIT, see [LICENSE](LICENSE).
