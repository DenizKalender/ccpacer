#!/usr/bin/env python3
"""ccpacer: use your weekly Claude Code limit before it resets.

Checks your weekly Claude limit and reminds you before unused capacity
disappears at the weekly reset. Usage comes from the rate limits Claude Code
passes to its status line on every reply.

Standard library only, Python 3.9+.
"""
import argparse
import collections
import datetime as dt
import json
import math
import os
import random
import statistics
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("CCPACER_CONFIG_DIR", "~/.config/ccpacer")).expanduser()
STATE_DIR = Path(os.environ.get("CCPACER_STATE_DIR", "~/.local/state/ccpacer")).expanduser()
CONFIG_FILE = CONFIG_DIR / "config.json"
STATE_FILE = STATE_DIR / "state.json"
READINGS_FILE = STATE_DIR / "readings.jsonl"
LOG_FILE = STATE_DIR / "ccpacer.log"

DEFAULTS = {
    # Zone for every time shown and every clock setting. Empty: the Mac's zone, like Claude Code.
    "timezone": "",
    # Times to check. Used by the launchd installer.
    "check_times": ["18:05", "20:00", "22:00"],
    # Your waking day. day_end may be after midnight.
    "day_start": "09:00",
    "day_end": "02:00",
    "max_sessions_per_day": 3,
    # Weekly percent used by one full 5-hour session. Replaced by measured
    # values when auto_calibrate is on and enough readings exist.
    "pct_per_session": 10.0,
    "auto_calibrate": True,
    # At or above this weekly percent the week counts as finished.
    "finish_threshold": 98,
    # How often to remind: easy, normal, heavy, last_call, silent (see MODES).
    # A mode fills the settings below; any of them set in config.json wins.
    "mode": "normal",
    "good_job_per_week": 3,
    "good_job_min_gap_hours": 40,
    "absence_days": 3,
    # Reminders a day for behind, away and good job (rare messages don't count).
    "max_reminders_per_day": 3,
    # Hours between "behind" reminders: more than 2 days left, 1 to 2 days, under 1 day.
    "behind_gaps_hours": [24, 12, 3],
    # Hold behind, away and good job until this many hours before the reset (0: any time).
    "remind_within_hours": 0,
    # Only send between these times. Checks outside them stay silent.
    "notify_hours": "10:00-23:59",
    "stale_hours": 12,
    # At the weekly reset: how last week went, and the streak of weeks above 90%.
    "weekly_recap": True,
    # How messages address you and in which voice (see VOICES).
    "name": "",
    "voice": "direct",
    # Senders: menubar (banner from the menu bar app), macos (plain macOS banner, without the app).
    "notify": ["menubar"],
    "history_file": "~/.claude/history.jsonl",
    # Set by /ccpacer:setup when the questions were answered or skipped.
    "setup_done": False,
    # Where to show the meter: "statusline" (Claude Code), "menubar" (native macOS app).
    "views": ["statusline", "menubar"],
    # A status line command that was there before ccpacer; its output is kept in front.
    "statusline_command": "",
    # Menu bar test button that cycles through every message wording.
    "preview_menu": False,
}


# ---------- small helpers ----------

def log(msg):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    line = f"{dt.datetime.now().isoformat(timespec='seconds')} {msg}"
    with open(LOG_FILE, "a") as f:
        f.write(line + "\n")


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


MODES = {
    "easy": {"max_reminders_per_day": 1, "behind_gaps_hours": [24, 24, 24],
             "good_job_per_week": 1, "good_job_min_gap_hours": 72, "absence_days": 4},
    "normal": {"max_reminders_per_day": 3, "behind_gaps_hours": [24, 12, 3],
               "good_job_per_week": 3, "good_job_min_gap_hours": 40, "absence_days": 3},
    "heavy": {"max_reminders_per_day": 6, "behind_gaps_hours": [12, 6, 2],
              "good_job_per_week": 7, "good_job_min_gap_hours": 20, "absence_days": 2},
}
# Last call: quiet until the final day, then Heavy. Silent: Normal's numbers, but nothing is sent.
MODES["last_call"] = dict(MODES["heavy"], remind_within_hours=24)
MODES["silent"] = dict(MODES["normal"])


def load_config():
    """Defaults, then the chosen mode, then the user's own settings."""
    own = load_json(CONFIG_FILE, {})
    cfg = dict(DEFAULTS)
    cfg.update(MODES.get(own.get("mode", DEFAULTS["mode"]), {}))
    cfg.update(own)
    return cfg


def hm_minutes(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def minutes_of(t):
    return t.hour * 60 + t.minute


def in_range(now, spec):
    a, b = (hm_minutes(x) for x in spec.split("-"))
    m = minutes_of(now)
    return a <= m <= b if a <= b else (m >= a or m <= b)


def fmt_clock(t):
    """Claude's clock style: '4am', '11pm', '4:30am'."""
    h = t.hour % 12 or 12
    return f"{h}{':%02d' % t.minute if t.minute else ''}{'am' if t.hour < 12 else 'pm'}"


def fmt_reset(ts, now):
    """Exactly like Claude's usage screen: '4am' today, else 'Dec 15 at 11pm'."""
    t = dt.datetime.fromtimestamp(ts)
    return fmt_clock(t) if t.date() == now.date() else f"{t:%b} {t.day} at {fmt_clock(t)}"


def fmt_time(ts, now):
    """For messages: 'tonight 11pm', 'today 4am', 'tomorrow 6am', 'yesterday 5pm', else like Claude."""
    t = dt.datetime.fromtimestamp(ts)
    days = (t.date() - now.date()).days
    if days == 0:
        return ("tonight " if t.hour >= 18 and t > now else "today ") + fmt_clock(t)
    if days == 1:
        return "tomorrow " + fmt_clock(t)
    if days == -1:
        return "yesterday " + fmt_clock(t)
    return fmt_reset(ts, now)


def zone_name(cfg):
    if cfg.get("timezone"):
        return cfg["timezone"]
    path = os.path.realpath("/etc/localtime")
    return path.split("zoneinfo/", 1)[1] if "zoneinfo/" in path else time.tzname[0]


def fmt_span(hours):
    if hours < 48:
        h = max(1, round(hours))
        return f"{h} hour" + ("s" if h != 1 else "")
    d = round(hours / 24)
    return f"{d} day" + ("s" if d != 1 else "")


def fmt_pct(x):
    return f"{round(x)}%"


# ---------- reading usage ----------

def read_readings():
    rows = []
    try:
        with open(READINGS_FILE) as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    except FileNotFoundError:
        pass
    return rows


def append_reading(r):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(READINGS_FILE, "a") as f:
        f.write(json.dumps(r) + "\n")


# ---------- calibration ----------

def calibrate(readings, cfg):
    """Weekly percent per full session, from readings inside one 5-hour window."""
    samples, a = [], None
    for b in readings:
        if b.get("five") is None:
            a = None
            continue
        if a is None or a["five_reset"] != b["five_reset"] or a["seven_reset"] != b["seven_reset"]:
            a = b
            continue
        d5 = b["five"] - a["five"]
        d7 = b["seven"] - a["seven"]
        if d5 >= 15 and d7 >= 0:
            samples.append(d7 / d5 * 100)
            a = b
        elif d5 < 0 or d7 < 0:
            a = b
    samples = samples[-10:]
    if len(samples) >= 3:
        return round(statistics.median(samples), 1), len(samples)
    return None, len(samples)


# ---------- planning ----------

def possible_sessions(now, reset, cfg):
    """Sessions you could still start before the reset, within waking hours."""
    ds = hm_minutes(cfg["day_start"])
    awake = (hm_minutes(cfg["day_end"]) - ds) % 1440 or 1440
    total = 0
    d = now.date() - dt.timedelta(days=1)
    while True:
        w_start = dt.datetime.combine(d, dt.time()) + dt.timedelta(minutes=ds)
        if w_start >= reset:
            break
        w_end = w_start + dt.timedelta(minutes=awake)
        a, b = max(w_start, now), min(w_end, reset)
        if b > a:
            hours = (b - a).total_seconds() / 3600
            # A partial window counts once it has 2 hours or more.
            total += min(cfg["max_sessions_per_day"], math.floor((hours + 3) / 5))
        d += dt.timedelta(days=1)
    return total


def last_active(cfg, readings):
    """Latest sign of real use: a typed Claude Code prompt or a usage increase."""
    best = 0.0
    path = Path(os.path.expanduser(cfg["history_file"]))
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 65536))
            for line in f.read().decode("utf-8", "ignore").splitlines()[1:]:
                try:
                    best = max(best, json.loads(line).get("timestamp", 0) / 1000)
                except (json.JSONDecodeError, AttributeError):
                    pass
    except FileNotFoundError:
        pass
    base = None
    for r in readings:
        if base is None or r["seven_reset"] != base["seven_reset"] or r["seven"] < base["seven"]:
            base = r
        elif r["seven"] - base["seven"] >= 1:
            best = max(best, r["t"])
            base = r
    return best or None


FREE_HOURS = 12  # finish this long before the reset (sleep): the hint and the colours aim here


def week_pace(used, hours_left):
    """Green: on course to run out between 12 hours and 2 days before the reset. Below that
    yellow, above it blue. 5 points of slack, so the first hours of a week don't flip colours."""
    gone = 168 - hours_left
    if used < min(100.0, gone * 100 / (168 - FREE_HOURS)) - 5:
        return "slipping"
    if used > gone * 100 / 120 + 5:
        return "ahead"
    return "on_track"


def codex_reading():
    """Codex's own limits, from the newest Codex session log (Codex writes them after every reply)."""
    d = CODEX_SESSIONS
    for _ in range(3):  # sessions/YYYY/MM/DD
        subs = sorted(x for x in d.iterdir() if x.is_dir()) if d.is_dir() else []
        if not subs:
            return None
        d = subs[-1]
    for f in sorted(d.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True):
        with f.open("rb") as fh:
            fh.seek(max(0, f.stat().st_size - 262144))
            lines = fh.read().decode(errors="ignore").splitlines()
        for line in reversed(lines):
            if '"rate_limits"' not in line:
                continue
            try:
                e = json.loads(line)
                five, week = e["payload"]["rate_limits"]["primary"], e["payload"]["rate_limits"]["secondary"]
                return {"t": dt.datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp(),
                        "five": float(five["used_percent"]), "five_reset": five["resets_at"],
                        "seven": float(week["used_percent"]), "seven_reset": week["resets_at"]}
            except (ValueError, KeyError, TypeError):
                continue
    return None


def codex_view(cfg, now):
    """Codex rows for the menu and status line, or None unless Codex was used this week."""
    r = codex_reading()
    t = now.timestamp()
    if not r or r["seven_reset"] <= t:
        return None
    hours = (r["seven_reset"] - t) / 3600
    state = "finished" if r["seven"] >= cfg["finish_threshold"] else week_pace(r["seven"], hours)
    session = None
    if r["five_reset"] > t:
        five_h = (r["five_reset"] - t) / 3600
        session = {"pct": r["five"], "left": time_left(five_h), "color": PIE_COLORS[session_state(r["five"], five_h)]}
    return {"session": session, "week": {"pct": r["seven"], "left": time_left(hours), "color": PIE_COLORS[state]}}


def plan(reading, now, cfg, pct):
    used = reading["seven"]
    reset = dt.datetime.fromtimestamp(reading["seven_reset"])
    hours_left = max(0.0, (reset - now).total_seconds() / 3600)
    needed = max(0.0, 100 - used) / pct
    possible = possible_sessions(now, reset, cfg)
    spare = possible - needed
    if used >= cfg["finish_threshold"]:
        state = "finished"
    elif needed > possible + 0.5:
        state = "lost"
    elif needed >= possible / 2:
        state = "behind"
    else:
        state = week_pace(used, hours_left)
    return {
        "used": used, "reset_ts": reading["seven_reset"], "hours_left": hours_left,
        "needed": needed, "possible": possible, "spare": spare, "state": state,
        "pct": pct,
    }


def sessions_left(p):
    """Sessions of the week's budget left, one decimal (4.6)."""
    return max(0.1, round(p["needed"], 1))


def per_day(p):
    """Sessions a day still needed to finish by the reset, keeping 12 hours free (sleep).
    One decimal (2.3, not a rounded-up 3)."""
    days = max(1.0, (p["hours_left"] - FREE_HOURS) / 24)
    return max(0.1, round(p["needed"] / days, 1))


# ---------- voices ----------
# Every voice gets the same facts; only the framing changes. {to} is the
# address built from "address" and the configured name. A custom voice file
# (~/.config/ccpacer/voices/<voice>.json) overrides any of these keys.
# The built-in voices live in voices.json next to this script.

VOICES = json.loads(Path(__file__).resolve().with_name("voices.json").read_text())


def num(n):
    return f"{n:.1f}".removesuffix(".0") if isinstance(n, float) else str(n)


def plural(n, word="session"):
    n = num(n)
    return f"{n} {word}" + ("" if n == "1" else "s")


def pick_variant(options, key, state, rng=None, turn=None):
    """Choose a wording not used recently, so messages don't repeat.
    Without state: wording number `turn` (cycles through all), else a fixed one chosen by rng."""
    if isinstance(options, str):
        return options
    if turn is not None:
        return options[turn % len(options)]
    if state is None:
        return rng.choice(options) if rng else options[0]
    recent = state.setdefault("recent_variants", {}).get(key, [])
    fresh = [i for i in range(len(options)) if i not in recent] or list(range(len(options)))
    i = random.choice(fresh)
    state["recent_variants"][key] = (recent + [i])[-(len(options) - 1):] if len(options) > 1 else []
    return options[i]


def voice_templates(cfg):
    base = dict(VOICES["direct"])
    name = cfg.get("voice", "direct")
    base.update(VOICES.get(name, {}))
    custom = CONFIG_DIR / "voices" / f"{name}.json"
    base.update(load_json(custom, {}))
    return base


def say(cfg, kind, now, p=None, state=None, rng=None, turn=None, **kw):
    """Render one message in the configured voice, rotating its wordings.
    The name is used in about 1 of 3 sent messages (the voice's title, like "Sire", always)."""
    t = voice_templates(cfg)
    if state is not None:
        turn = state.get("name_turn", 0)
        state["name_turn"] = turn + 1
        named = turn % 3 == 0
    else:
        named = rng.random() < 1 / 3 if rng else True
    who = t["address"].format(name=cfg.get("name", "") if named else "").strip()
    v = dict(kw)
    if p:
        # Same count as the hint: whole sessions today on the last day, else budget left (6.1).
        n = max(1, math.ceil(p["needed"])) if p["hours_left"] < 24 else sessions_left(p)
        v.update(used=fmt_pct(p["used"]), reset=fmt_time(p["reset_ts"], now),
                 left=fmt_span(p["hours_left"]), n_s=plural(n), per_day_s=plural(per_day(p)),
                 lost=fmt_pct(max(0, (p["needed"] - p["possible"]) * p["pct"])))
    if kind == "behind" and p and p["hours_left"] < 24:
        kind = "behind_today"
    text = pick_variant(t[kind], f"{cfg.get('voice', 'direct')}:{kind}", state, rng, turn).format(to=who, **v)
    if not who:
        # No name and no title: drop the leading ", " and capitalise.
        text = text.lstrip(", ")
        text = text[:1].upper() + text[1:]
    return text



# ---------- deciding what to send ----------

def new_week(resets_at):
    return {"resets_at": resets_at, "finished": False, "lost": False,
            "last_behind": 0, "good_jobs": 0, "last_good_job": 0,
            "good_job_used": 0, "away_for": 0}


def week_finals(readings, now):
    """Final weekly usage of each finished week: {reset_ts: highest reading}."""
    out = {}
    for r in readings:
        if r["seven_reset"] <= now.timestamp():
            out[r["seven_reset"]] = max(out.get(r["seven_reset"], 0), r["seven"])
    return out


def recap(cfg, now, p, old_reset, readings):
    finals = week_finals(readings, now)
    if old_reset not in finals:
        return None
    weeks = 0
    for reset in sorted(finals, reverse=True):
        if finals[reset] < 90:
            break
        weeks += 1
    kind = "recap_streak" if weeks >= 2 else "recap"
    return kind, say(cfg, kind, now, p, last=fmt_pct(finals[old_reset]), weeks=weeks)


def decide(p, reading, prev, state, now, cfg, active_ts, readings=()):
    """Return a list of (kind, text) to send and update state in place."""
    out = []
    ts = now.timestamp()
    week = state.get("week")

    if not week:
        week = new_week(reading["seven_reset"])
    elif week["resets_at"] != reading["seven_reset"]:
        if week["resets_at"] > ts + 3600:
            out.append(("reset_moved", say(cfg, "reset_moved", now, p, was=fmt_time(week["resets_at"], now))))
        elif cfg["weekly_recap"]:
            r = recap(cfg, now, p, week["resets_at"], readings)
            if r:
                out.append(r)
        week = new_week(reading["seven_reset"])
    elif prev and prev["seven_reset"] == reading["seven_reset"] and prev["seven"] - reading["seven"] >= 20:
        out.append(("limit_reset", say(cfg, "limit_reset", now, p, was=fmt_pct(prev["seven"]))))
        week = new_week(reading["seven_reset"])
    state["week"] = week

    day = now.strftime("%Y-%m-%d")
    if state.get("sent_day", {}).get("date") != day:
        state["sent_day"] = {"date": day, "count": 0}

    def room():
        within = cfg["remind_within_hours"]
        if within and p["hours_left"] > within:
            return False
        return state["sent_day"]["count"] < cfg["max_reminders_per_day"]

    def counted(kind, text):
        state["sent_day"]["count"] += 1
        return (kind, text)

    s = p["state"]
    if s == "finished":
        if not week["finished"]:
            week["finished"] = True
            out.append(("finished", say(cfg, "finished", now, p, state)))
        return out
    if s == "lost":
        if not week["lost"]:
            week["lost"] = True
            out.append(("lost", say(cfg, "lost", now, p, state)))
        return out

    away_days = 0
    if active_ts:
        away_days = int((ts - active_ts) // 86400)
    if away_days >= cfg["absence_days"] and week["away_for"] != int(active_ts):
        if room():
            week["away_for"] = int(active_ts)
            week["last_behind"] = ts
            out.append(counted("away", say(cfg, "away", now, p, state, days=away_days)))
        return out

    if s in ("behind", "slipping"):
        h = p["hours_left"]
        if h > 6 * 24:
            return out  # the first day of a week is too early to call it behind
        far, mid, near = cfg["behind_gaps_hours"]
        gap = far if h > 48 else mid if h > 24 else near
        if s == "slipping":
            gap *= 2  # yellow reminds half as often as orange
        if ts - week["last_behind"] >= gap * 3600 and room():
            week["last_behind"] = ts
            out.append(counted(s if s == "slipping" else "behind", say(cfg, s, now, p, state)))
        return out

    # on track
    # Praise only real recent progress, never during an absence.
    progressed = p["used"] >= week["good_job_used"] + p["pct"] / 2
    if (away_days < cfg["absence_days"]
            and week["good_jobs"] < cfg["good_job_per_week"]
            and ts - week["last_good_job"] >= cfg["good_job_min_gap_hours"] * 3600
            and progressed and room()):
        week["good_jobs"] += 1
        week["last_good_job"] = ts
        week["good_job_used"] = p["used"]
        out.append(counted("good_job", say(cfg, "good_job", now, p, state)))
    return out


# ---------- sending ----------

def osa(script, *args):
    r = subprocess.run(["osascript", "-", *args], input=script, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())
    return r.stdout.strip()


def send(cfg, kind, text):
    sent = []
    title = voice_templates(cfg).get("title", "Claude usage")
    for ch in cfg["notify"]:
        try:
            if ch == "menubar":
                # A banner from the menu bar app, sliding in at the top right.
                q = urllib.parse.urlencode({"title": title, "body": text}, quote_via=urllib.parse.quote)
                subprocess.run(["open", "-g", f"ccpacer://notify?{q}"], check=True, capture_output=True)
            elif ch == "macos":
                osa('on run argv\ndisplay notification (item 1 of argv) with title (item 2 of argv)\nend run', text, title)
            else:
                raise RuntimeError(f"unknown channel {ch}")
            sent.append(ch)
        except Exception as e:  # one broken channel must not block the others
            log(f"send via {ch} failed: {e}")
    log(f"sent {kind} via {sent}: {text}")
    return sent


# ---------- commands ----------

FRESH_MINUTES = 60


def get_reading(readings, now):
    """The last reading (saved by the status line), and whether it is fresh."""
    last = readings[-1] if readings else None
    if not last:
        return None, False, "no reading yet"
    age = round((now.timestamp() - last["t"]) / 60)
    return last, age < FRESH_MINUTES, f"reading from {age} min ago"


def session_pct(cfg, readings):
    """Weekly percent per session, and the measured value (None if not measured yet)."""
    if not cfg["auto_calibrate"]:
        return cfg["pct_per_session"], None
    measured, _ = calibrate(readings, cfg)
    return (measured or cfg["pct_per_session"]), measured


def cmd_check(args):
    cfg, state = load_config(), load_json(STATE_FILE, {})
    now = dt.datetime.now()
    readings = read_readings()
    # The reading the previous check saw, to notice a free reset in between.
    prev = state.get("last_seen")
    reading, fresh, why = get_reading(readings, now)
    sends, p = [], None

    # No reading yet (fresh install): stay quiet, the next Claude Code reply brings one.
    if reading is not None:
        state["last_seen"] = {k: reading[k] for k in ("seven", "seven_reset")}
        reading = roll_forward(reading, now)
        age_h = (now.timestamp() - reading["t"]) / 3600
        pct, measured = session_pct(cfg, readings)
        p = plan(reading, now, cfg, pct)
        if fresh or age_h < 3:
            sends += decide(p, reading, prev if fresh else None, state, now, cfg, last_active(cfg, readings),
                            readings)
            cal = state.setdefault("calibration", {})
            known = cal.get("pct")
            if measured and known and abs(measured - known) / known > 0.3:
                sends.append(("limits_changed", say(cfg, "limits_changed", now, p,
                                                    measured=fmt_pct(measured), known=fmt_pct(known))))
            if measured and (not known or abs(measured - known) / known > 0.3):
                cal["pct"] = measured
        elif age_h >= cfg["stale_hours"] and now.timestamp() - state.get("last_stale", 0) >= 86400:
            state["last_stale"] = now.timestamp()
            sends.append(("stale", say(cfg, "stale", now, p, age=fmt_span(age_h))))

    if cfg["mode"] == "silent" and sends:
        if not args.dry_run:
            log(f"silent mode, not sent: {[k for k, _ in sends]}")
        sends = []
    quiet = not in_range(now, cfg["notify_hours"])
    if args.dry_run or args.verbose:
        print(f"reading: {'fresh' if fresh else 'cached'} ({why})")
        if reading:
            print(json.dumps(reading))
            print(json.dumps(p, default=str))
        print("quiet hours" if quiet else "notify hours")
        for k, t in sends:
            print(f"would send [{k}]: {t}" if args.dry_run or quiet else f"send [{k}]: {t}")
    if args.dry_run:
        return
    if quiet and sends:
        log(f"quiet hours, held back: {[k for k, _ in sends]}")
        # Let the next check in notify hours decide again.
        state = load_json(STATE_FILE, {})
        sends = []
    if len(sends) > 1:
        log(f"one banner per check, dropped: {[k for k, _ in sends[1:]]}")
    for kind, text in sends[:1]:
        send(cfg, kind, text)
    save_json(STATE_FILE, state)


def cmd_status(args):
    cfg = load_config()
    now = dt.datetime.now()
    readings = read_readings()
    reading, fresh, why = get_reading(readings, now)
    if not reading:
        print(f"No reading available ({why}).")
        return
    reading = roll_forward(reading, now)
    pct, measured = session_pct(cfg, readings)
    p = plan(reading, now, cfg, pct)
    zone = zone_name(cfg)
    if reading.get("five") is not None:
        print(f"Current session: {fmt_pct(reading['five'])} used, resets {fmt_reset(reading['five_reset'], now)} ({zone}).")
    print(f"Current week: {fmt_pct(p['used'])} used, resets {fmt_reset(p['reset_ts'], now)} ({zone}), "
          f"{fmt_span(p['hours_left'])} left.")
    print(f"Reading: {why}.")
    src = f"measured from {calibrate(readings, cfg)[1]} samples" if measured else "default, not measured yet"
    print(f"One session ~ {pct}% of the week ({src}).")
    print(f"Budget left: {plural(sessions_left(p))}. Room for {p['possible']} more before the reset. State: {p['state']}.")


def cmd_test(args):
    cfg = load_config()
    send(cfg, "test", say(cfg, "test", dt.datetime.now()))
    print("sent via", cfg["notify"])


def cmd_simulate(args):
    cfg = load_config()
    now = dt.datetime.now().replace(second=0, microsecond=0)
    reset = now + dt.timedelta(hours=args.hours_left)
    reading = {"t": now.timestamp(), "seven": args.used, "seven_reset": int(reset.timestamp()),
               "five": None, "five_reset": None}
    p = plan(reading, now, cfg, args.pct or cfg["pct_per_session"])
    state = {}
    active = now.timestamp() - args.away_days * 86400
    sends = decide(p, reading, None, state, now, cfg, active)
    print(f"state={p['state']} needed={p['needed']:.1f} possible={p['possible']} spare={p['spare']:.1f}")
    for k, t in sends:
        print(f"[{k}] {t}")
    if not sends:
        print("(nothing to send)")


# ---------- views: status line and menu bar ----------

def last_reading():
    """The newest reading, read from the end of the file (views run often)."""
    try:
        with open(READINGS_FILE, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 4096))
            lines = f.read().decode("utf-8", "ignore").splitlines()
    except FileNotFoundError:
        return None
    for line in reversed(lines):
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            continue
    return None


def parse_ts(v):
    if isinstance(v, (int, float)):
        return int(v / 1000 if v > 1e11 else v)
    return int(dt.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp())


def statusline_reading(data, now):
    """A reading from the rate_limits Claude Code passes to the status line, if any."""
    rl = data.get("rate_limits") or {}
    seven, five = rl.get("seven_day"), rl.get("five_hour")
    try:
        return {
            "t": now.timestamp(),
            "seven": round(float(seven["used_percentage"]), 1),
            "seven_reset": parse_ts(seven["resets_at"]),
            "five": round(float(five["used_percentage"]), 1) if five else None,
            "five_reset": parse_ts(five["resets_at"]) if five else None,
            "src": "statusline",
        }
    except (TypeError, KeyError, ValueError):
        return None


def is_behind(r, last):
    """Idle sessions keep passing the numbers they last saw: usage never drops within a window.
    Two exceptions, told apart by the 5-hour window (one window moves the week by about 13
    points, never 20): a drop of 20+ points from a session in the current or a newer window is a
    free reset; a rise of 20+ without a newer window is an idle session from before that reset."""
    if not last:
        return False
    if r["seven_reset"] != last.get("seven_reset"):
        return r["seven_reset"] <= r["t"]
    newer = (r["five_reset"] or 0) >= (last.get("five_reset") or 0)
    if last.get("seven", 0) - r["seven"] >= 20:
        return not (newer and (r["five_reset"] or 0) > r["t"])
    if r["seven"] - last.get("seven", 0) >= 20:
        return (r["five_reset"] or 0) <= (last.get("five_reset") or 0)
    return (r["seven"] < last.get("seven", 0)
            or (r["five"] is not None and r["five_reset"] == last.get("five_reset")
                and r["five"] < (last.get("five") or 0)))


def worth_saving(r, last):
    """Keep a reading as soon as it changes. Same numbers are never saved again: the status
    line also runs on a timer with Claude Code's last data, which would look like a fresh reading."""
    return not last or any(r[k] != last.get(k) for k in ("seven", "seven_reset", "five", "five_reset"))


def short_left(hours):
    """Terminal width: 5.9d, 4.1h, 30m."""
    if hours >= 24:
        return f"{num(round(hours / 24, 1))}d"
    if hours >= 1:
        return f"{num(round(hours, 1))}h"
    return f"{max(1, round(hours * 60))}m"


def meter(cfg, reading, now):
    """The facts every view shows."""
    pct, measured = session_pct(cfg, read_readings())
    p = plan(reading, now, cfg, pct)
    need = max(1, math.ceil(p["needed"]))
    if p["state"] == "finished":
        hint = short = "done"
    elif p["state"] == "lost":
        lost = fmt_pct(max(0, (p["needed"] - p["possible"]) * p["pct"]))
        hint, short = f"about {lost} will go unused", f"{lost} will go unused"
    else:
        # The colour already says on track or behind; the words say what to do.
        today = p["hours_left"] < 24
        per = f"{plural(need)} today" if today else f"{plural(per_day(p))} a day"
        hint = f"do {per} \u00b7 {plural(sessions_left(p))} of budget left"
        short = f"{plural(need)} today" if today else f"{num(per_day(p))} sessions/day"
    glyph = voice_templates(cfg).get("glyph", "")
    # hint: the menu bar's words; short: the same advice for the terminal.
    return {"plan": p, "hint": hint, "short": short, "glyph": (glyph + " ") if glyph else "",
            "age_h": (now.timestamp() - reading["t"]) / 3600, "measured": measured}


def cmd_statusline(args):
    now = dt.datetime.now()
    raw = sys.stdin.read()
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        data = {}
    cfg = load_config()
    parts = []
    if cfg["statusline_command"]:
        try:
            r = subprocess.run(cfg["statusline_command"], shell=True, input=raw, capture_output=True,
                               text=True, timeout=5)
            if r.stdout.strip():
                parts.append(r.stdout.strip().splitlines()[0])
        except (OSError, subprocess.TimeoutExpired):
            pass
    last = last_reading()
    reading = statusline_reading(data, now)
    if reading and is_behind(reading, last):
        reading = None
    if reading and worth_saving(reading, last):
        append_reading(reading)
    reading = reading or last
    if reading:
        reading = roll_forward(reading, now)
        m = meter(cfg, reading, now)
        p = m["plan"]
        five = reading.get("five")
        five_left = max(0.0, (reading.get("five_reset") or 0) - now.timestamp()) / 3600
        session = (paint(fmt_pct(five), PIE_COLORS[session_state(five, five_left)])
                   + grey(f" \u00b7 {short_left(five_left)}") if five is not None else grey("no session"))
        text = (f"{m['glyph']}\u23f3 {session}  \U0001f5d3 {paint(fmt_pct(p['used']), PIE_COLORS[p['state']])}"
                + grey(f" \u00b7 {short_left(p['hours_left'])}") + f" \u00b7 {m['short']}")
        if m["age_h"] >= cfg["stale_hours"]:
            text += grey(f" \u00b7 reading {short_left(m['age_h'])} old")
        cx = codex_view(cfg, now)
        if cx:
            w, sn = cx["week"], cx["session"]
            text += "  Codex " + (f"\u23f3 {paint(fmt_pct(sn['pct']), sn['color'])} " if sn else "")
            text += f"\U0001f5d3 {paint(fmt_pct(w['pct']), w['color'])}"
        parts.append(text)
    print(" \u00b7 ".join(parts))


def session_state(used, hours_left):
    """Colour for the 5-hour session, from the pace needed to use the rest before it resets.
    An even pace is 20% an hour; 2x is hard work, 3x is out of reach."""
    gone = 5 - hours_left
    if used >= 98 or used > gone * 20 + 15:
        return "ahead"
    rate = (100 - used) / max(hours_left, 0.01)
    return "on_track" if rate <= 25 else "slipping" if rate <= 40 else "behind" if rate <= 60 else "lost"


def paint(text, rgb):
    return f"\033[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m{text}\033[0m"


def grey(text):
    return f"\033[38;2;142;142;147m{text}\033[0m"


def roll_forward(reading, now):
    """After a reset passes with no new reading yet, the new week starts at 0%."""
    r = dict(reading)
    week = 7 * 86400
    if r["seven_reset"] <= now.timestamp():
        r["seven"] = 0.0
        r["seven_reset"] += week * math.ceil((now.timestamp() - r["seven_reset"]) / week + 1e-9)
    if r.get("five_reset") and r["five_reset"] <= now.timestamp():
        r["five"] = r["five_reset"] = None
    return r


def cmd_meter(args):
    now = dt.datetime.now()
    cfg, state = load_config(), load_json(STATE_FILE, {})
    reading = last_reading()
    if reading:
        reading = roll_forward(reading, now)
    if not reading:
        print("no reading yet")
        return
    m = meter(cfg, reading, now)
    p = m["plan"]
    v = menu_view(cfg, state, reading, m, now)
    print(json.dumps(dict(v, pie=pie_png(p["used"], PIE_COLORS[p["state"]])), indent=2))


def time_left(hours):
    """3.2 days left, 4 hrs left, 35 min left: one decimal, dropped when 0."""
    if hours >= 24:
        n = f"{hours / 24:.1f}".removesuffix(".0")
        return f"{n} day{'s' if n != '1' else ''} left"
    if hours >= 1:
        n = f"{hours:.1f}".removesuffix(".0")
        return f"{n} hr{'s' if n != '1' else ''} left"
    return f"{max(1, round(hours * 60))} min left"


def menu_view(cfg, state, reading, m, now):
    """Everything the menu bar app shows."""
    p = m["plan"]
    kind = {"finished": "finished", "lost": "lost", "behind": "behind", "slipping": "slipping",
            "on_track": "good_job", "ahead": "ahead"}[p["state"]]
    if kind == "behind" and p["hours_left"] < 24:
        kind = "behind_today"
    # Same wording all day; a new line each day, going through all of them before any comes back.
    rng = random.Random(f"{kind}:{p['reset_ts']}:{now.date()}")
    message = say(cfg, "menu_" + kind, now, p, rng=rng, turn=now.toordinal())
    preview = None
    samples = sample_messages(cfg, now) if cfg["preview_menu"] and "preview" in state else []
    if samples:
        label, text, err = samples[state["preview"] % len(samples)]
        message = text or err
        preview = f"Preview {state['preview'] % len(samples) + 1}/{len(samples)}: {label}"
    five = reading.get("five")
    session = None
    if five is not None:
        hours = max(0.0, reading["five_reset"] - now.timestamp()) / 3600
        session = {"pct": five, "left": time_left(hours), "color": PIE_COLORS[session_state(five, hours)]}
    age_min = round(m["age_h"] * 60)
    hint = None
    if p["state"] in ("behind", "slipping", "on_track", "ahead"):
        hint = m["hint"][0].upper() + m["hint"][1:]
    # The budget left is in the hint under the bars, so it isn't repeated here.
    details = []
    if session:
        details.append(f"This session resets: {fmt_reset(reading['five_reset'], now)}")
    details.append(f"Week resets {dt.datetime.fromtimestamp(p['reset_ts']):%a}, {fmt_reset(p['reset_ts'], now)}")
    notes = [f"Last reading: {f'{age_min} min' if age_min < 60 else fmt_span(m['age_h'])} ago"]
    notes.append(f"1 session = about {fmt_pct(p['pct'])} of your week ({'measured' if m['measured'] else 'estimate'})")
    return {
        "title": fmt_pct(p["used"]) + ("?" if m["age_h"] >= cfg["stale_hours"] else ""),
        "state": p["state"], "color": PIE_COLORS[p["state"]], "message": message, "preview": preview,
        "session": session, "week": {"pct": p["used"], "left": time_left(p["hours_left"])},
        "stale": f"Last reading {fmt_span(m['age_h'])} old" if m["age_h"] >= cfg["stale_hours"] else None,
        "details": details, "notes": notes, "codex": codex_view(cfg, now),
        "hint": hint,
        "modes": [{"id": k, "label": f"{mode_label(k)}: {hint}", "checked": cfg["mode"] == k}
                  for k, hint in MODE_HINTS.items()],
        "mode": mode_label(cfg["mode"]),
        "voices": [{"id": k, "label": k.capitalize(), "checked": cfg["voice"] == k} for k in voice_names()],
        "voice": cfg["voice"].capitalize(),
        "preview_menu": cfg["preview_menu"],
    }


PIE_COLORS = {"ahead": (10, 132, 255), "on_track": (52, 199, 89), "slipping": (255, 204, 0), "behind": (255, 149, 0), "lost": (255, 59, 48),
              "finished": (10, 132, 255)}


def pie_png(used, rgb=(142, 142, 147), slices=10, px=36):
    """Menu bar pie: one slice per tenth of the week inside a ring, the used part solid, the rest faint.
    PNG at 144 dpi, so macOS draws it at 18 pt."""
    import base64
    import struct
    import zlib
    c, r, gap, n = px / 2, px / 2 - 1, 0.9, 4
    rows = []
    for y in range(px):
        row = bytearray()
        for x in range(px):
            used_a = rest_a = 0
            for sy in range(n):
                for sx in range(n):
                    dx, dy = x + (sx + 0.5) / n - c, y + (sy + 0.5) / n - c
                    d = math.hypot(dx, dy)
                    if d > r:
                        continue
                    if d > r - 2:
                        used_a += 1
                        continue
                    frac = (math.atan2(dx, -dy) / (2 * math.pi)) % 1
                    edge = abs(frac * slices - round(frac * slices)) / slices * 2 * math.pi * d
                    if edge < gap / 2 and d > 2:
                        continue
                    if frac * 100 < used:
                        used_a += 1
                    else:
                        rest_a += 1
            a = (255 * used_a + 70 * rest_a) // (n * n)
            row += bytes((*rgb, a)) if a else bytes(4)
        rows.append(b"\x00" + bytes(row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", px, px, 8, 6, 0, 0, 0))
           + chunk(b"pHYs", struct.pack(">IIB", 5669, 5669, 1))
           + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))
    return base64.b64encode(png).decode()


LABEL = "local.ccpacer.check"
PLIST = Path("~/Library/LaunchAgents").expanduser() / f"{LABEL}.plist"
# The schedule runs a stable copy, so plugin updates (new version folders)
# never leave launchd pointing at a path that no longer exists.
CODEX_SESSIONS = Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser() / "sessions"
APP_DIR = Path(os.environ.get("CCPACER_APP_DIR", "~/.local/share/ccpacer")).expanduser()
INSTALLED_SCRIPT = APP_DIR / "ccpacer.py"


def schedule_times(cfg):
    return sorted(set(cfg["check_times"]), key=hm_minutes)


def build_plist(cfg):
    import plistlib
    times = schedule_times(cfg)
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable,
                             str(INSTALLED_SCRIPT), "check"],
        "StartCalendarInterval": [{"Hour": hm_minutes(t) // 60, "Minute": hm_minutes(t) % 60} for t in times],
        "StandardOutPath": str(STATE_DIR / "launchd.out.log"),
        "StandardErrorPath": str(STATE_DIR / "launchd.err.log"),
    }).decode()


def cmd_install(args):
    cfg = load_config()
    xml = build_plist(cfg)
    if args.print:
        print(f"# {PLIST}")
        print(xml)
        return
    import shutil
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    APP_DIR.mkdir(parents=True, exist_ok=True)
    if Path(__file__).resolve() != INSTALLED_SCRIPT.resolve():
        shutil.copy2(Path(__file__).resolve(), INSTALLED_SCRIPT)
        shutil.copy2(Path(__file__).resolve().with_name("voices.json"), APP_DIR / "voices.json")
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
    PLIST.write_text(xml)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(PLIST)], capture_output=True, text=True)
    if r.returncode == 0:
        print(f"installed: checks daily at {', '.join(schedule_times(cfg))}")
        print(f"schedule file: {PLIST}")
        print(f"script copy: {INSTALLED_SCRIPT}")
        if "menubar" in cfg["views"]:
            build_app()
    else:
        print(f"launchctl failed: {r.stderr.strip()}")


APP_BUNDLE = Path("~/Applications/ccpacer.app").expanduser()
APP_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>ccpacer</string>
<key>CFBundleIdentifier</key><string>local.ccpacer.bar</string>
<key>CFBundleExecutable</key><string>ccpacer</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>LSUIElement</key><true/>
<key>LSMinimumSystemVersion</key><string>13.0</string>
<key>CFBundleURLTypes</key><array><dict>
<key>CFBundleURLName</key><string>local.ccpacer.bar</string>
<key>CFBundleURLSchemes</key><array><string>ccpacer</string></array>
</dict></array>
</dict></plist>
"""
APP_LABEL = "local.ccpacer.app"
APP_AGENT = Path("~/Library/LaunchAgents").expanduser() / f"{APP_LABEL}.plist"


def build_app(args=None):
    """Build the menu bar app from its Swift source next to this script, start it now and at every login.
    Built on this Mac, so it needs no developer account."""
    import plistlib
    src = Path(__file__).resolve().with_name("ccpacer-bar.swift")
    macos = APP_BUNDLE / "Contents" / "MacOS"
    macos.mkdir(parents=True, exist_ok=True)
    (APP_BUNDLE / "Contents" / "Info.plist").write_text(APP_PLIST)
    r = subprocess.run(["swiftc", "-O", "-parse-as-library", str(src), "-o", str(macos / "ccpacer")],
                       capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"build failed (needs Apple's developer tools: xcode-select --install)\n{r.stderr}")
    # A local signature for the whole bundle: without it macOS refuses the app's banners.
    subprocess.run(["codesign", "--force", "-s", "-", str(APP_BUNDLE)], capture_output=True)
    subprocess.run(["pkill", "-x", "ccpacer"], capture_output=True)
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{APP_LABEL}"], capture_output=True)
    APP_AGENT.write_bytes(plistlib.dumps({"Label": APP_LABEL, "RunAtLoad": True,
                                          "ProgramArguments": ["/usr/bin/open", str(APP_BUNDLE)]}))
    subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(APP_AGENT)], capture_output=True)
    print(f"menu bar app: {APP_BUNDLE}, starts at login ({APP_AGENT})")


def cmd_uninstall(args):
    import shutil
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    if PLIST.exists():
        PLIST.unlink()
    print("schedule removed")
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{APP_LABEL}"], capture_output=True)
    subprocess.run(["pkill", "-x", "ccpacer"], capture_output=True)
    if APP_AGENT.exists():
        APP_AGENT.unlink()
    if APP_BUNDLE.exists():
        shutil.rmtree(APP_BUNDLE)
        print(f"menu bar app removed ({APP_BUNDLE})")
    settings = Path("~/.claude/settings.json").expanduser()
    sl = load_json(settings, {}).get("statusLine") or {}
    if "ccpacer.py statusline" in sl.get("command", ""):
        print("Claude Code status line still points at ccpacer: remove or restore \"statusLine\" in "
              f"{settings} (it was: {load_config()['statusline_command'] or 'not set'})")
    if args.purge:
        for d in (APP_DIR, CONFIG_DIR, STATE_DIR):
            shutil.rmtree(d, ignore_errors=True)
        print(f"deleted {APP_DIR}, {CONFIG_DIR}, {STATE_DIR}")
    else:
        print(f"kept your settings and history in {CONFIG_DIR} and {STATE_DIR} (use --purge to delete)")


# ---------- setup helpers (used by the /ccpacer:setup skill) ----------

def cmd_configure(args):
    """Merge a JSON object into the config. Unknown keys are refused."""
    cfg = load_json(CONFIG_FILE, {})
    for key in args.unset or []:
        cfg.pop(key, None)
    if args.unset and not args.json:
        save_json(CONFIG_FILE, cfg)
    if args.json:
        new = json.loads(args.json)
        unknown = sorted(set(new) - set(DEFAULTS))
        if unknown:
            sys.exit(f"unknown settings: {', '.join(unknown)}")
        if CONFIG_FILE.exists():
            save_json(CONFIG_FILE.with_suffix(".json.bak"), cfg)
        cfg.update(new)
        save_json(CONFIG_FILE, cfg)
    print(json.dumps(load_config() if args.all else cfg, indent=2))


def history_times(cfg):
    out = []
    path = Path(os.path.expanduser(cfg["history_file"]))
    try:
        with open(path) as f:
            for line in f:
                try:
                    ts = json.loads(line).get("timestamp")
                except (json.JSONDecodeError, AttributeError):
                    continue
                if ts:
                    out.append(dt.datetime.fromtimestamp(ts / 1000))
    except FileNotFoundError:
        pass
    return sorted(out)


def infer_settings(times):
    """Guess waking day, work starts and sessions per day from prompt times."""
    if len(times) < 50:
        return None
    recent = [t for t in times if t >= times[-1] - dt.timedelta(days=90)] or times
    hours = [0] * 24
    for t in recent:
        hours[t.hour] += 1
    busy = [h >= 0.25 * max(hours) for h in hours]
    # Sleep: the longest run of quiet hours, wrapping around midnight.
    best, run_start = (0, 0), None
    for i in range(48):
        if not busy[i % 24]:
            run_start = i if run_start is None else run_start
            if i - run_start + 1 > best[0]:
                best = (i - run_start + 1, run_start)
        else:
            run_start = None
    sleep_len, sleep_start = min(best[0], 23), best[1] % 24
    day_start, day_end = (sleep_start + sleep_len) % 24, sleep_start
    awake = {(day_start + i) % 24 for i in range(24 - sleep_len)}
    # Work starts: the hours sessions most often begin (after a 2 hour gap),
    # at least 3 hours apart, at most 3 of them.
    begins, prev = collections.Counter(), None
    for t in recent:
        if (prev is None or (t - prev).total_seconds() > 7200) and t.hour in awake:
            begins[t.hour] += 1
        prev = t
    starts = []
    for h, _ in begins.most_common():
        if all(min((h - x) % 24, (x - h) % 24) >= 3 for x in starts):
            starts.append(h)
        if len(starts) == 3:
            break
    starts.sort(key=lambda h: (h - day_start) % 24)
    # Sessions per active day, from 5-hour windows.
    wins, end = collections.Counter(), None
    for t in recent:
        if end is None or t >= end:
            s = t.replace(minute=0, second=0, microsecond=0)
            end = s + dt.timedelta(hours=5)
            wins[s.date()] += 1
    per_day = sorted(wins.values())
    p80 = per_day[max(0, int(len(per_day) * 0.8) - 1)] if per_day else 2
    fmt = lambda h, m=0: f"{h % 24:02d}:{m:02d}"
    return {
        "day_start": fmt(day_start),
        "day_end": fmt(day_end),
        "max_sessions_per_day": max(1, min(4, p80)),
        "check_times": sorted({fmt(h, 30) for h in starts}, key=hm_minutes),
        "notify_hours": f"{fmt(day_start)}-{fmt(day_end) if day_end > day_start else '23:59'}",
        "_work_starts": [fmt(h) for h in starts],
        "_based_on": f"{len(recent)} prompts since {recent[0].date()}",
    }


def cmd_suggest(args):
    cfg = load_config()
    s = infer_settings(history_times(cfg))
    if not s:
        print(json.dumps({"error": "not enough Claude Code history to infer settings"}))
        return
    print(json.dumps(s, indent=2))


def sample_plan(now, hours=20, used=81.0):
    r = {"t": now.timestamp(), "seven": used, "seven_reset": int((now + dt.timedelta(hours=hours)).timestamp()),
         "five": None, "five_reset": None}
    return plan(r, now, DEFAULTS, 10.0)


SAMPLE_KW = {"last": "97%", "weeks": 3, "days": 3, "was": "Thu 10:00", "age": "30 hours", "measured": "5%", "known": "9%"}


def sample_messages(cfg, now):
    """Every wording of every message in the voice, with sample numbers: (label, text, error)."""
    out = []
    for kind, options in voice_templates(cfg).items():
        if kind in ("address", "glyph", "title"):
            continue
        base = kind.replace("menu_", "")
        p = sample_plan(now, 60 if base == "behind" else 20, {"lost": 40.0, "limit_reset": 5.0}.get(base, 81.0))
        kw = dict(SAMPLE_KW, was="80%" if kind == "limit_reset" else SAMPLE_KW["was"])
        for i in range(1 if isinstance(options, str) else len(options)):
            label = f"{kind} #{i + 1}"
            try:
                text = say(dict(cfg), kind, now,
                           p if kind not in ("test", "title") else None,
                           turn=i, **kw)
                out.append((label, text, None))
            except (KeyError, IndexError, ValueError) as e:
                out.append((label, None, str(e)))
    return out


def cmd_voice(args):
    if args.action == "template":
        print(json.dumps(VOICES["direct"], indent=2))
        return
    cfg = dict(load_config(), voice=args.name or load_config()["voice"])
    now = dt.datetime.now().replace(second=0, microsecond=0)
    bad = []
    for label, text, err in sample_messages(cfg, now):
        if err:
            bad.append(f"{label}: {err}")
            continue
        if "\u2014" in text:
            bad.append(f"{label}: contains an em dash")
        print(f"[{label}] {text}")
    if bad:
        print("problems:\n  " + "\n  ".join(bad))
        sys.exit(1)


# From quietest to busiest, the order the menu shows them in.
MODE_HINTS = {"silent": "no banners, menu bar only", "last_call": "quiet until the final day, then up to 6",
              "easy": "1 reminder a day at most", "normal": "up to 3 a day", "heavy": "up to 6 a day"}


def mode_label(mode):
    return mode.replace("_", " ").capitalize()


def voice_names():
    custom = sorted(f.stem for f in (CONFIG_DIR / "voices").glob("*.json"))
    return list(VOICES) + [v for v in custom if v not in VOICES]


def cmd_set(args):
    """Menu bar settings: switch mode or voice."""
    allowed = {"mode": list(MODE_HINTS) + ["custom"], "voice": voice_names()}[args.key]
    if args.value not in allowed:
        sys.exit(f"{args.key} must be one of: {', '.join(allowed)}")
    cfg = load_json(CONFIG_FILE, {})
    cfg[args.key] = args.value
    save_json(CONFIG_FILE, cfg)
    print(f"{args.key} set to {args.value}")


def cmd_preview(args):
    """Menu bar test button: step through the sample messages, or go back to live."""
    state = load_json(STATE_FILE, {})
    if args.action == "off":
        state.pop("preview", None)
    else:
        n = len(sample_messages(load_config(), dt.datetime.now()))
        state["preview"] = (state.get("preview", -1) + 1) % n
    save_json(STATE_FILE, state)


def cmd_hook_session_start(args):
    """Offer setup once, silently. Never probes, never prints when set up."""
    cfg = load_json(CONFIG_FILE, {})
    state = load_json(STATE_FILE, {})
    if cfg.get("setup_done") or state.get("setup_offered"):
        return
    state["setup_offered"] = dt.datetime.now().isoformat(timespec="seconds")
    save_json(STATE_FILE, state)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": (
        "The ccpacer plugin was just installed and is not set up yet. In your first reply, after "
        "handling anything urgent the user asked, add one short line: \"Thanks for installing "
        "ccpacer. It has a few quick questions for a better experience: run /ccpacer:setup, "
        "or skip and it will work them out from your usage.\" Say it once, then drop it.")}}))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ccpacer", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="scheduled run: read usage, maybe notify")
    c.add_argument("--dry-run", action="store_true", help="show what would be sent, change nothing")
    c.add_argument("--verbose", action="store_true")
    c.set_defaults(fn=cmd_check)
    s = sub.add_parser("status", help="print current usage and pace")
    s.set_defaults(fn=cmd_status)
    t = sub.add_parser("test", help="send a test notification")
    t.set_defaults(fn=cmd_test)
    m = sub.add_parser("simulate", help="show the message for a made-up situation")
    m.add_argument("--used", type=float, required=True)
    m.add_argument("--hours-left", type=float, required=True)
    m.add_argument("--away-days", type=float, default=0)
    m.add_argument("--pct", type=float)
    m.set_defaults(fn=cmd_simulate)
    i = sub.add_parser("install", help="schedule checks with launchd (macOS)")
    i.add_argument("--print", action="store_true", help="show the launchd file, change nothing")
    i.set_defaults(fn=cmd_install)
    u = sub.add_parser("uninstall", help="remove the launchd schedule")
    u.add_argument("--purge", action="store_true", help="also delete settings, history and the script copy")
    u.set_defaults(fn=cmd_uninstall)
    g = sub.add_parser("configure", help="show settings, or merge --json into them")
    g.add_argument("--json", help='settings to merge, e.g. \'{"name": "Sam"}\'')
    g.add_argument("--all", action="store_true", help="include defaults in the output")
    g.add_argument("--unset", nargs="+", help="remove settings so the mode or default applies again")
    g.set_defaults(fn=cmd_configure)
    q = sub.add_parser("suggest", help="infer settings from your Claude Code history")
    q.set_defaults(fn=cmd_suggest)
    v = sub.add_parser("voice", help="voice template or check")
    v.add_argument("action", choices=["template", "check"])
    v.add_argument("name", nargs="?")
    v.set_defaults(fn=cmd_voice)
    sl = sub.add_parser("statusline", help="Claude Code status line (reads its JSON on stdin)")
    sl.set_defaults(fn=cmd_statusline)
    mt = sub.add_parser("meter", help="print what the menu bar app shows, as JSON")
    mt.add_argument("--format", choices=["json"], default="json")
    mt.set_defaults(fn=cmd_meter)
    st = sub.add_parser("set", help="switch mode or voice")
    st.add_argument("key", choices=["mode", "voice"])
    st.add_argument("value")
    st.set_defaults(fn=cmd_set)
    pv = sub.add_parser("preview", help="menu bar test button: next sample message, or off")
    pv.add_argument("action", choices=["next", "off"])
    pv.set_defaults(fn=cmd_preview)
    nb = sub.add_parser("app", help="build and start the native menu bar app (macOS)")
    nb.set_defaults(fn=build_app)
    h = sub.add_parser("hook-session-start", help=argparse.SUPPRESS)
    h.set_defaults(fn=cmd_hook_session_start)
    args = ap.parse_args(argv)
    zone = load_config()["timezone"]
    if zone:
        os.environ["TZ"] = zone
        time.tzset()
    args.fn(args)


if __name__ == "__main__":
    main()
