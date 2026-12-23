---
name: setup
description: Set up or change ccpacer. A short welcome, an optional safety check of the plugin's own code, a few preference questions (or skip and infer them from usage history), one consent step, then a test banner. Use when the user runs /ccpacer:setup, asks to set up or change ccpacer, or has just installed it.
user-invocable: true
---

# ccpacer setup

Tone: warm, short, plain words. One idea per message. No em dashes. Ask every question with AskUserQuestion (the user can always pick "Other" to type their own answer). Never ask what you can find out yourself.

`S` below means: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/ccpacer.py"` (if that variable is empty, the script is at `../../scripts/ccpacer.py` relative to this file).

## 1. Welcome

Say, in your own words and briefly: "Thanks for installing ccpacer. It reminds you to use your weekly Claude limit before it resets, and tells you when you're on pace. It runs on this computer only and never reads your chats or credentials."

Then ask "How do you want to start?":
- "Check the code first (Recommended)": go to 2, then 3.
- "Answer a few questions": go to 3.
- "Skip, work it out from my usage": go to 3 and use the skip path.

## 2. Safety check (only if chosen)

Read every plugin file completely: `scripts/ccpacer.py`, `scripts/ccpacer-bar.swift` (compiled into the menu bar app), `scripts/voices.json`, `hooks/hooks.json`, `commands/*.md`, `skills/*/SKILL.md`, `.claude-plugin/*.json`, and the repo's `README.md` if it is there (two folders up). Report in at most 8 lines:
- what it reads, what it writes, what it runs, what it sends over the network
- whether anything goes beyond its stated purpose, compared with the README section "What this does" (without the README: with the welcome text in step 1)

Be honest. If something looks wrong, say so and recommend stopping. Mention that a check like this is strong but not proof.

## 3. Gather

First run `xcode-select -p`. If it fails, Apple's free developer tools are missing (they bring `python3` for the schedule and `swiftc` for the app): ask the user to run `xcode-select --install`, wait for it to finish, then continue.

Run `S suggest` (reads only the timestamps of the user's Claude Code prompts) and `S configure` (settings saved earlier, if any). Use earlier answers as the defaults on a re-run. Take a likely first name from `git config user.name`, if set.

Skip path: use the suggested values, mode `normal`, voice `direct`, no name, both views, `notify: ["menubar"]`, then go to 5.

## 4. Questions

Mark inferred values as the first option with "(from your usage)". Two AskUserQuestion calls.

First call:
1. "What should reminders call you?" Options: the likely first name, "No name".
2. "How should reminders sound?" Options, each with a preview of a "behind" line from `S voice check <voice>`: "Direct (plain and professional)", "Calm: Zen or Butler", "Playful: Steward, Coach or Captain", "Make my own". For Calm or Playful, ask one follow-up with those voices as options, each with its preview line.
3. "When do you usually work with Claude?" First option: "<day_start> to <day_end>, usually starting around <_work_starts> (from your usage)". Second: "Let me type them".

Second call:
4. "How often should I remind you?" Options:
   - "Normal: up to 3 a day, more often near the reset (Recommended)"
   - "Fewer: Easy, Last call or Silent"
   - "More: Heavy, up to 6 a day, early warnings, praise daily"
   - "Custom: let me tune it"
   For Fewer, one follow-up: "Easy: at most 1 a day", "Last call: quiet until the final day, then up to 6", "Silent: no messages, menu bar and status line only". Save as `mode`: `easy`, `normal`, `heavy`, `last_call`, `silent`.
   Custom: start from Normal and ask, in one call, about the settings in `S configure --all` the user wants to change: `max_reminders_per_day`, `behind_gaps_hours` (hours between "behind" reminders with more than 2 days, 1 to 2 days, under 1 day left), `good_job_per_week`, `absence_days`. Save only the values that differ from Normal.
5. "Add the Mac menu bar app too?" Options: "Yes (Recommended): pie, bars and banners", "No, the status line is enough". The status line is always on: it is where the readings come from. Save `views`: `["statusline", "menubar"]` with `notify: ["menubar"]`, or `["statusline"]` with `notify: ["macos"]`.

### Make my own voice

Ask in one call:
- "What kind of world?" Options: "Fantasy epic", "Royal court or strategy game", "Sci-fi crew", "Butler or household staff" (Other: name a series, game or book).
- "How formal?" Options: "Very formal", "Friendly", "Casual".
- "How playful?" Options: "Subtle", "Medium", "Full theatre".

Run `S voice template` for the keys. Write `~/.config/ccpacer/voices/<short-name>.json` with every key, in the style of that world. Invent the phrasing; never copy lines from books, films or games. Keep every placeholder the direct template uses in that message (`{to}`, `{used}`, `{reset}`, `{left}`, `{n_s}`, `{per_day_s}`, `{days}`, `{lost}`, `{was}`, `{age}`, `{measured}`, `{known}`): the numbers must survive any voice. `address` may use `{name}`. Run `S voice check <short-name>` until it passes, show three sample lines, and ask "Keep this voice?" (Keep / Adjust).

## 5. Consent (before changing anything)

Show exactly what will happen, as a short list:
- Save settings to `~/.config/ccpacer/config.json` (show the values).
- Copy the script to `~/.local/share/ccpacer/` and add one macOS schedule file, `~/Library/LaunchAgents/local.ccpacer.check.plist`, running at the check times.
- Status line (always, it is the data source): add `"statusLine": {"type": "command", "command": "/usr/bin/python3 ~/.local/share/ccpacer/ccpacer.py statusline", "refreshInterval": 30}` (`refreshInterval` keeps the time left ticking while Claude is idle) to `~/.claude/settings.json`. If a `statusLine` already exists, save its command as `statusline_command` (its output stays in front) and show the before and after. Back the file up first and change nothing else in it.
- Menu bar (if chosen): builds `~/Applications/ccpacer.app` from the plugin's Swift source (needs `xcode-select --install` if `swiftc` is missing) and starts it at login with `~/Library/LaunchAgents/local.ccpacer.app.plist`. macOS asks once to allow its banners.
- Nothing leaves the computer.
- Undo any time: `S uninstall` (add `--purge` to delete settings and history too).

Ask "Go ahead?": "Yes, set it up", "Change something", "Cancel". On Cancel, change nothing and say how to come back (`/ccpacer:setup`).

## 6. Apply

1. `S configure --json '<json>'` with: `name`, `voice`, `notify`, `day_start`, `day_end`, `max_sessions_per_day`, `check_times`, `notify_hours`, `mode`, any custom values, `views`, `statusline_command` (if any), `setup_done: true`.
2. Edit `~/.claude/settings.json` for the status line, then `S install` (also builds and starts the menu bar app).
3. `S test`, then ask whether it arrived.
4. `S status`, and show it. A fresh install has no reading until Claude Code's status line runs once (the next reply).
5. Close in at most 5 lines: when the first check runs, `/ccpacer:status` to look any time, `/ccpacer:setup` to change answers, and the uninstall command.

## Rules

- The only Claude setting ever changed is the `statusLine` entry in step 5, after the user agreed. Never touch other settings, scheduled tasks or cloud tasks.
- Not on macOS: the schedule, menu bar app and banners don't apply. Say so plainly and stop after saving settings; Linux scheduling isn't supported in this version.
- If a command fails, show the error in one line and stop.
