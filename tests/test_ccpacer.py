import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

# Never read or write the real config and state.
_SANDBOX = tempfile.mkdtemp()
os.environ["CCPACER_CONFIG_DIR"] = f"{_SANDBOX}/cfg"
os.environ["CCPACER_STATE_DIR"] = f"{_SANDBOX}/state"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugins" / "ccpacer" / "scripts"))
import ccpacer as nudger  # noqa: E402

CFG = dict(nudger.DEFAULTS)
NOW = dt.datetime(2026, 12, 6, 18, 5)  # Sunday 18:05


def reading(used, hours_left, five=None):
    reset = NOW + dt.timedelta(hours=hours_left)
    return {"t": NOW.timestamp(), "seven": used, "seven_reset": int(reset.timestamp()),
            "five": five, "five_reset": None}


class PossibleSessions(unittest.TestCase):
    def test_same_evening(self):
        # 18:05 to 23:00, one window fits.
        reset = NOW.replace(hour=23, minute=0)
        self.assertEqual(nudger.possible_sessions(NOW, reset, CFG), 1)

    def test_capped_per_day(self):
        reset = NOW + dt.timedelta(days=3)
        # Sun 18:05 to 02:00 (2) + Mon (3) + Tue (3) + Wed 09:00 to 18:05 (2)
        self.assertEqual(nudger.possible_sessions(NOW, reset, CFG), 10)

    def test_after_midnight_counts_as_previous_day(self):
        late = dt.datetime(2026, 12, 7, 0, 30)
        reset = dt.datetime(2026, 12, 7, 1, 30)
        self.assertEqual(nudger.possible_sessions(late, reset, CFG), 0)


class States(unittest.TestCase):
    def state_of(self, used, hours):
        return nudger.plan(reading(used, hours), NOW, CFG, 10.0)["state"]

    def test_states(self):
        self.assertEqual(self.state_of(98, 30), "finished")
        self.assertNotEqual(self.state_of(96, 6), "finished")
        self.assertEqual(self.state_of(45, 100), "on_track")
        # 20% used with 4 days left needs 8 of 14 session slots: orange.
        self.assertEqual(self.state_of(20, 100), "behind")
        # The last day stays calm when little is left (few slots alone made it orange before).
        self.assertEqual(self.state_of(96, 10), "on_track")
        self.assertEqual(self.state_of(85, 30), "on_track")
        # Behind the line that finishes 12 hours early, with slots to spare: yellow.
        self.assertEqual(nudger.plan(reading(12, 141), NOW, CFG, 13.3)["state"], "slipping")
        self.assertEqual(self.state_of(60, 78), "on_track")
        # Well ahead of the 6-day pace: blue.
        self.assertEqual(self.state_of(70, 100), "ahead")
        self.assertEqual(self.state_of(60, 29), "behind")
        self.assertEqual(self.state_of(10, 29), "lost")


class Decide(unittest.TestCase):
    def run_decide(self, used, hours, state, at=NOW, active_days_ago=0):
        # hours: reset time counted from NOW, so it stays fixed across calls
        r = reading(used, hours)
        p = nudger.plan(r, at, CFG, 10.0)
        return nudger.decide(p, r, None, state, at, CFG, at.timestamp() - active_days_ago * 86400)

    def test_no_behind_on_the_first_day_of_a_week(self):
        self.assertEqual(self.run_decide(2, 150, {}), [])
        self.assertEqual([k for k, _ in self.run_decide(2, 140, {})], ["behind"])

    def test_check_sees_a_free_reset_and_a_passed_week(self):
        now = dt.datetime.now().timestamp()
        nudger.save_json(nudger.CONFIG_FILE, {"notify_hours": "00:00-23:59"})
        try:
            def check(rows):
                nudger.READINGS_FILE.unlink(missing_ok=True)
                for r in rows:
                    nudger.append_reading(r)
                with mock.patch.object(nudger, "send") as send:
                    nudger.cmd_check(mock.Mock(dry_run=False, verbose=False))
                return [c.args[1:] for c in send.call_args_list]

            nudger.STATE_FILE.unlink(missing_ok=True)
            week = {"seven_reset": now + 3 * 86400, "five": None, "five_reset": None}
            check([dict(week, t=now, seven=80.0)])
            sent = check([dict(week, t=now, seven=30.0)])
            self.assertEqual([k for k, _ in sent], ["limit_reset"])

            nudger.STATE_FILE.unlink(missing_ok=True)
            sent = check([{"t": now - 15 * 3600, "seven": 99.0, "seven_reset": now - 3600, "five": None, "five_reset": None}])
            self.assertEqual([k for k, _ in sent], ["stale"])
            self.assertNotIn("99%", sent[0][1])
        finally:
            nudger.CONFIG_FILE.unlink(missing_ok=True)
            nudger.STATE_FILE.unlink(missing_ok=True)
            nudger.READINGS_FILE.unlink(missing_ok=True)

    def test_finished_once_per_week(self):
        st = {}
        self.assertEqual([k for k, _ in self.run_decide(98, 30, st)], ["finished"])
        self.assertEqual(self.run_decide(98, 30, st), [])

    def test_good_job_limited(self):
        st = {}
        self.assertEqual([k for k, _ in self.run_decide(45, 100, st)], ["good_job"])
        self.assertEqual(self.run_decide(50, 100, st, NOW + dt.timedelta(hours=2)), [])

    def test_behind_repeats_after_gap(self):
        st = {}
        self.assertEqual([k for k, _ in self.run_decide(60, 29, st)], ["behind"])
        self.assertEqual(self.run_decide(60, 29, st, NOW + dt.timedelta(hours=1)), [])

    def test_away(self):
        st = {}
        out = self.run_decide(30, 70, st, active_days_ago=3.2)
        self.assertEqual(out[0][0], "away")
        self.assertIn("3 days", out[0][1])
        self.assertEqual(self.run_decide(30, 70, st, active_days_ago=3.2), [])

    def test_recap_with_streak_at_the_reset(self):
        old = int((NOW - dt.timedelta(hours=1)).timestamp())
        hist = [{"t": 0, "seven": s, "seven_reset": old - w * 7 * 86400}
                for w, s in [(2, 95), (1, 92), (0, 60), (0, 97)]]
        st = {"week": nudger.new_week(old)}
        r = reading(2, 167)
        p = nudger.plan(r, NOW, CFG, 10.0)
        out = nudger.decide(p, r, None, st, NOW, dict(CFG, name="Sam"), NOW.timestamp(), hist)
        self.assertEqual(out[0][0], "recap_streak")
        self.assertIn("97%", out[0][1])
        self.assertIn("3 weeks in a row", out[0][1])

    def test_reset_moved(self):
        st = {"week": nudger.new_week(int((NOW + dt.timedelta(days=2)).timestamp()))}
        out = self.run_decide(20, 100, st)
        self.assertEqual(out[0][0], "reset_moved")

    def test_no_em_dashes(self):
        for used, hours, away in [(98, 30, 0), (20, 100, 0), (60, 29, 0), (10, 29, 0), (30, 70, 4)]:
            for _, text in self.run_decide(used, hours, {}, active_days_ago=away):
                self.assertNotIn("\u2014", text)


class Calibration(unittest.TestCase):
    def test_median_of_window_samples(self):
        rows, t = [], 0
        for five, seven in [(0, 50), (40, 54), (80, 58), (90, 59)]:
            rows.append({"t": t, "five": five, "five_reset": 1, "seven": seven, "seven_reset": 2})
            t += 1
        rows.append({"t": t, "five": 0, "five_reset": 3, "seven": 59, "seven_reset": 2})
        rows.append({"t": t + 1, "five": 50, "five_reset": 3, "seven": 64, "seven_reset": 2})
        pct, n = nudger.calibrate(rows, CFG)
        self.assertEqual(n, 3)
        self.assertEqual(pct, 10.0)


class Voices(unittest.TestCase):
    KINDS = {"finished": {}, "good_job": {}, "behind": {}, "away": {"days": 3}, "lost": {},
             "reset_moved": {"was": "Thu 10:00"}, "limit_reset": {"was": "80%"},
             "recap": {"last": "97%"}, "recap_streak": {"last": "97%", "weeks": 3},
             "stale": {"age": "30 hours"}, "limits_changed": {"measured": "5%", "known": "9%"}}

    def test_every_voice_renders_every_kind(self):
        for voice in nudger.VOICES:
            cfg = dict(CFG, voice=voice, name="Sam")
            for hours in (100, 20):
                p = nudger.plan(reading(81, hours), NOW, CFG, 10.0)
                for kind, kw in self.KINDS.items():
                    text = nudger.say(cfg, kind, NOW, p, **kw)
                    if kind not in ("limits_changed", "recap", "recap_streak"):
                        self.assertIn("81%", text, (voice, kind))
                    self.assertIn("Sam", text)
                    self.assertNotIn("\u2014", text)
                    self.assertNotIn("{", text)
            self.assertNotIn("{", nudger.say(cfg, "test", NOW))
            # Dropdown lines leave the numbers to the bars below them.
            p = nudger.plan(reading(81, 100), NOW, CFG, 10.0)
            for kind in ("ahead", "good_job", "slipping", "behind", "behind_today", "finished", "lost"):
                text = nudger.say(cfg, "menu_" + kind, NOW, p)
                self.assertNotRegex(text, r"\d", (voice, kind))
                self.assertNotIn("{", text)

    def test_message_and_hint_give_the_same_sessions_left(self):
        p = nudger.plan(reading(20, 146), NOW, CFG, 13.3)
        self.assertEqual(nudger.plural(nudger.sessions_left(p)), "6 sessions")
        seen = 0
        for voice in nudger.VOICES:
            for kind in ("good_job", "menu_good_job", "menu_ahead"):
                for i in range(12):
                    text = nudger.say(dict(CFG, voice=voice), kind, NOW, p, state={}, turn=i)
                    if "{n_s}" in str(nudger.voice_templates(dict(CFG, voice=voice))[kind]):
                        seen += "6 sessions" in text
                        self.assertNotIn("7 sessions", text, (voice, kind))
        self.assertGreater(seen, 0)

    def test_today_wording_and_name(self):
        p = nudger.plan(reading(81, 20), NOW, CFG, 10.0)
        self.assertEqual(nudger.say(dict(CFG, name="Sam"), "behind", NOW, p),
                         f"Sam, behind pace: 81% used, 20 hours to reset ({nudger.fmt_time(p['reset_ts'], NOW)}). "
                         "2 sessions needed today.")
        self.assertTrue(nudger.say(CFG, "behind", NOW, p).startswith("Behind pace: 81%"))
        self.assertTrue(nudger.say(dict(CFG, voice="steward"), "behind", NOW, p).startswith("Sire, the final day"))

    def test_relative_times(self):
        at = lambda **k: (NOW + dt.timedelta(**k)).timestamp()  # NOW is Sun 18:05
        self.assertEqual(nudger.fmt_time(at(hours=5), NOW), "tonight 11:05pm")
        self.assertEqual(nudger.fmt_time(at(hours=-6), NOW), "today 12:05pm")
        self.assertEqual(nudger.fmt_time(at(hours=12), NOW), "tomorrow 6:05am")
        self.assertEqual(nudger.fmt_time(at(days=3), NOW), "Dec 9 at 6:05pm")
        self.assertEqual(nudger.fmt_time(at(days=-1), NOW), "yesterday 6:05pm")
        # Claude's usage screen: '4am' today, 'Dec 15 at 11pm' otherwise
        self.assertEqual(nudger.fmt_reset(at(hours=-14, minutes=-5), NOW), "4am")
        self.assertEqual(nudger.fmt_reset(at(days=9, hours=4, minutes=55), NOW), "Dec 15 at 11pm")

    def test_name_in_one_of_three_sent_messages(self):
        p = nudger.plan(reading(81, 20), NOW, CFG, 10.0)
        st = {}
        named = [nudger.say(dict(CFG, name="Sam"), "behind", NOW, p, st).startswith("Sam") for _ in range(6)]
        self.assertEqual(named, [True, False, False, True, False, False])
        steward = nudger.say(dict(CFG, name="Sam", voice="steward"), "behind", NOW, p, {"name_turn": 1})
        self.assertTrue(steward.startswith("Sire, "))

    def test_view_wording_is_stable(self):
        p = nudger.plan(reading(81, 20), NOW, CFG, 10.0)
        a = {nudger.say(CFG, "behind", NOW, p, rng=nudger.random.Random("x")) for _ in range(5)}
        self.assertEqual(len(a), 1)

    def test_plural(self):
        self.assertEqual(nudger.plural(1), "1 session")
        self.assertEqual(nudger.plural(3), "3 sessions")


class Modes(unittest.TestCase):
    def test_daily_cap_holds_behind(self):
        cfg = dict(CFG, max_reminders_per_day=1, behind_gaps_hours=[1, 1, 1])
        st = {}
        sent = []
        for h in range(5):
            at = NOW + dt.timedelta(hours=h)
            r = reading(40, 60)
            sent += nudger.decide(nudger.plan(r, at, cfg, 10.0), r, None, st, at, cfg, at.timestamp())
        self.assertEqual([k for k, _ in sent], ["behind"])

    def test_last_call_waits_for_the_final_day(self):
        cfg = dict(CFG, **nudger.MODES["last_call"])
        st = {}
        r = reading(40, 60)
        self.assertEqual(nudger.decide(nudger.plan(r, NOW, cfg, 10.0), r, None, st, NOW, cfg, NOW.timestamp()), [])
        later = NOW + dt.timedelta(hours=40)
        r = reading(80, 60)
        out = nudger.decide(nudger.plan(r, later, cfg, 10.0), r, None, st, later, cfg, later.timestamp())
        self.assertEqual([k for k, _ in out], ["behind"])

    def test_wordings_rotate_without_repeats(self):
        st = {}
        options = nudger.VOICES["direct"]["behind"]
        seen = [nudger.pick_variant(options, "direct:behind", st) for _ in range(len(options))]
        self.assertEqual(sorted(seen), sorted(options))
        for _ in range(30):
            a = nudger.pick_variant(options, "direct:behind", st)
            b = nudger.pick_variant(options, "direct:behind", st)
            self.assertNotEqual(a, b)


class Views(unittest.TestCase):
    def sl(self, seven, five, seven_reset=2000000000, five_reset=1900000000):
        data = {"rate_limits": {"seven_day": {"used_percentage": seven, "resets_at": seven_reset}}}
        if five is not None:
            data["rate_limits"]["five_hour"] = {"used_percentage": five, "resets_at": five_reset}
        return nudger.statusline_reading(data, NOW)

    def test_reads_epoch_and_iso_resets(self):
        r = self.sl(94, 47, "2026-12-08T23:00:00Z", 1796752800000)
        self.assertEqual(r["seven_reset"], 1796770800)
        self.assertEqual(r["five_reset"], 1796752800)
        self.assertIsNone(nudger.statusline_reading({}, NOW))

    def test_idle_session_numbers_are_ignored(self):
        last = self.sl(94, 47)
        self.assertTrue(nudger.is_behind(self.sl(9, None), last))
        self.assertTrue(nudger.is_behind(self.sl(94, 20), last))
        self.assertFalse(nudger.is_behind(self.sl(95, 50), last))
        self.assertFalse(nudger.is_behind(self.sl(3, 1, seven_reset=2000600000), last))

    def test_free_reset_is_kept_and_old_numbers_after_it_ignored(self):
        before = self.sl(94, 47)
        after = self.sl(30, 5)                       # same windows, 64 points lower: a free reset
        self.assertFalse(nudger.is_behind(after, before))
        self.assertTrue(nudger.is_behind(before, after))   # an idle session still at 94%
        next_window = self.sl(55, 10, five_reset=1900018000)
        self.assertFalse(nudger.is_behind(next_window, after))

    def test_status_line_shows_session_week_and_advice(self):
        import io
        import re
        now = dt.datetime.now().timestamp()
        data = {"rate_limits": {"five_hour": {"used_percentage": 50, "resets_at": now + 3.7 * 3600},
                                "seven_day": {"used_percentage": 14, "resets_at": now + 5.9 * 86400}}}
        nudger.READINGS_FILE.unlink(missing_ok=True)
        try:
            with mock.patch("sys.stdin", io.StringIO(json.dumps(data))), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                nudger.cmd_statusline(None)
            line = re.sub(r"\x1b\[[0-9;]*m", "", out.getvalue().strip())
            self.assertIn("\u23f3 50% \u00b7 3.7h  \U0001f5d3 14% \u00b7 5.9d \u00b7 ", line)
            self.assertEqual([nudger.short_left(h) for h in (141.7, 4.1, 0.5)], ["5.9d", "4.1h", "30m"])
            self.assertRegex(line, r"5.9d \u00b7 \d(\.\d)? sessions/day$")
        finally:
            nudger.READINGS_FILE.unlink(missing_ok=True)

    def test_saving_keeps_changes_at_once_and_never_repeats(self):
        last = self.sl(94, 47)
        self.assertTrue(nudger.worth_saving(dict(last, t=last["t"] + 5, five=48.0), last))
        self.assertFalse(nudger.worth_saving(dict(last, t=last["t"] + 2 * 3600), last))

    def test_calibration_survives_dense_readings(self):
        rows = [{"t": i, "five": float(i), "five_reset": 1, "seven": 50 + i / 10, "seven_reset": 2}
                for i in range(0, 91)]
        pct, n = nudger.calibrate(rows, CFG)
        self.assertEqual(n, 6)
        self.assertEqual(pct, 10.0)

    def test_new_week_starts_at_zero_before_a_reading(self):
        r = reading(95, -2, five=50)
        r["five_reset"] = int((NOW - dt.timedelta(hours=1)).timestamp())
        new = nudger.roll_forward(r, NOW)
        self.assertEqual(new["seven"], 0.0)
        self.assertEqual(new["seven_reset"], r["seven_reset"] + 7 * 86400)
        self.assertIsNone(new["five"])
        self.assertEqual(nudger.roll_forward(reading(50, 10), NOW)["seven"], 50)

    def test_slipping_is_yellow_and_reminds_less_often(self):
        st = {}
        r = reading(12, 141)
        p = nudger.plan(r, NOW, CFG, 13.3)
        sent = nudger.decide(p, r, None, st, NOW, CFG, NOW.timestamp())
        self.assertEqual([k for k, _ in sent], ["slipping"])
        self.assertIn("little behind", sent[0][1])   # softer than orange's "behind pace"
        later = NOW + dt.timedelta(hours=CFG["behind_gaps_hours"][0] + 1)
        self.assertEqual(nudger.decide(p, r, None, st, later, CFG, later.timestamp()), [])
        self.assertEqual(nudger.PIE_COLORS["slipping"], (255, 204, 0))
        m = nudger.meter(CFG, reading(20, 100), NOW)
        self.assertEqual(m["hint"], "do 2.2 sessions a day \u00b7 8 sessions of budget left")

    def test_session_colour_follows_pace(self):
        st = nudger.session_state
        self.assertEqual(st(0, 5), "on_track")      # fresh window, 20% an hour
        self.assertEqual(st(30, 2.5), "slipping")   # 28% an hour needed
        self.assertEqual(st(50, 1), "behind")       # 50% an hour
        self.assertEqual(st(60, 0.5), "lost")       # 80% an hour, out of reach
        self.assertEqual(st(70, 3), "ahead")        # runs out before the reset
        self.assertEqual(st(99, 2), "ahead")

    def test_codex_limits_come_from_its_newest_session_log(self):
        with tempfile.TemporaryDirectory() as d:
            day = Path(d) / "2026" / "12" / "11"
            day.mkdir(parents=True)
            t = NOW.timestamp()
            ev = {"timestamp": "2026-12-11T10:00:00.000Z", "type": "event_msg", "payload": {
                "type": "token_count", "rate_limits": {
                    "primary": {"used_percent": 30.0, "window_minutes": 300, "resets_at": t + 2.5 * 3600},
                    "secondary": {"used_percent": 12.0, "window_minutes": 10080, "resets_at": t + 6 * 86400}}}}
            (day / "rollout-a.jsonl").write_text('{"type":"session_meta"}\n' + json.dumps(ev) + "\n")
            with mock.patch.object(nudger, "CODEX_SESSIONS", Path(d)):
                v = nudger.codex_view(CFG, NOW)
                self.assertEqual(v["week"]["pct"], 12.0)
                self.assertEqual(v["week"]["left"], "6 days left")
                self.assertEqual(v["session"]["color"], nudger.PIE_COLORS["slipping"])
                ev["payload"]["rate_limits"]["secondary"]["resets_at"] = t - 60
                (day / "rollout-a.jsonl").write_text(json.dumps(ev) + "\n")
                self.assertIsNone(nudger.codex_view(CFG, NOW))
            with mock.patch.object(nudger, "CODEX_SESSIONS", Path(d) / "none"):
                self.assertIsNone(nudger.codex_view(CFG, NOW))

    def test_time_left_reads_like_a_person(self):
        tl = nudger.time_left
        self.assertEqual(tl(78), "3.2 days left")
        self.assertEqual(tl(72), "3 days left")
        self.assertEqual(tl(24), "1 day left")
        self.assertEqual(tl(4), "4 hrs left")
        self.assertEqual(tl(3.94), "3.9 hrs left")
        self.assertEqual(tl(1), "1 hr left")
        self.assertEqual(tl(0.5), "30 min left")

    def test_pie_is_a_png(self):
        import base64
        data = base64.b64decode(nudger.pie_png(94))
        self.assertTrue(data.startswith(b"\x89PNG"))
        self.assertNotEqual(nudger.pie_png(10), nudger.pie_png(90))

    def test_on_track_still_says_per_day_and_work_left(self):
        r = reading(60, 100)
        m = nudger.meter(CFG, r, NOW)
        n = nudger.plural(nudger.sessions_left(m["plan"]))
        self.assertEqual(m["hint"], f"do {nudger.plural(nudger.per_day(m['plan']))} a day \u00b7 {n} of budget left")
        view = nudger.menu_view(CFG, {}, r, m, NOW)
        self.assertTrue(view["details"][0].startswith("Week resets") or view["details"][0].startswith("This session"))
        self.assertFalse(any("Budget left" in x for x in view["details"] + view["notes"]))
        self.assertEqual([x["id"] for x in view["modes"]], ["silent", "last_call", "easy", "normal", "heavy"])
        self.assertEqual(view["hint"], "D" + m["hint"][1:])
        behind = reading(20, 100)
        mb = nudger.meter(CFG, behind, NOW)
        nb = nudger.plural(nudger.sessions_left(mb["plan"]))
        self.assertEqual(nudger.menu_view(CFG, {}, behind, mb, NOW)["hint"],
                         f"Do 2.2 sessions a day \u00b7 {nb} of budget left")
        self.assertEqual(nudger.sessions_left({"needed": 40 / 13}), 3.1)

    def test_meter_wording_per_state(self):
        for used, hours, word in [(98, 30, "done"), (60, 100, "a day"), (80, 8, "today"), (10, 20, "unused")]:
            m = nudger.meter(CFG, reading(used, hours), NOW)
            self.assertIn(word, m["hint"])


class Setup(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = Path(tempfile.mkdtemp())
        self.saved = (nudger.CONFIG_DIR, nudger.CONFIG_FILE, nudger.STATE_DIR, nudger.STATE_FILE)
        nudger.CONFIG_DIR, nudger.STATE_DIR = self.tmp / "cfg", self.tmp / "state"
        nudger.CONFIG_FILE, nudger.STATE_FILE = nudger.CONFIG_DIR / "config.json", nudger.STATE_DIR / "state.json"

    def tearDown(self):
        nudger.CONFIG_DIR, nudger.CONFIG_FILE, nudger.STATE_DIR, nudger.STATE_FILE = self.saved

    def test_infer_finds_work_starts(self):
        times = []
        for d in range(60):
            day = dt.datetime(2026, 10, 1) + dt.timedelta(days=d)
            for h, m in [(10, 5), (10, 40), (11, 20), (16, 10), (17, 0), (18, 30), (22, 15), (23, 30), (0, 40), (1, 30)]:
                times.append(day.replace(hour=h, minute=m) + (dt.timedelta(days=1) if h < 3 else dt.timedelta()))
        s = nudger.infer_settings(sorted(times))
        self.assertEqual(s["_work_starts"], ["10:00", "16:00", "22:00"])
        self.assertEqual(s["day_start"], "10:00")
        self.assertEqual(s["day_end"], "02:00")
        self.assertEqual(s["max_sessions_per_day"], 3)

    def test_configure_refuses_unknown_keys(self):
        import argparse
        with self.assertRaises(SystemExit):
            nudger.cmd_configure(argparse.Namespace(json='{"nmae": "x"}', all=False, unset=None))
        nudger.cmd_configure(argparse.Namespace(json='{"name": "Sam"}', all=False, unset=None))
        self.assertEqual(nudger.load_json(nudger.CONFIG_FILE, {})["name"], "Sam")

    def test_mode_fills_settings_and_own_values_win(self):
        nudger.save_json(nudger.CONFIG_FILE, {"mode": "easy", "absence_days": 5})
        cfg = nudger.load_config()
        self.assertEqual(cfg["max_reminders_per_day"], 1)
        self.assertEqual(cfg["behind_gaps_hours"], [24, 24, 24])
        self.assertEqual(cfg["absence_days"], 5)

    def test_set_switches_mode_and_refuses_unknown(self):
        import argparse
        nudger.cmd_set(argparse.Namespace(key="mode", value="heavy"))
        self.assertEqual(nudger.load_config()["max_reminders_per_day"], 6)
        with self.assertRaises(SystemExit):
            nudger.cmd_set(argparse.Namespace(key="voice", value="pirate"))

    def test_hook_offers_setup_once(self):
        import io, contextlib
        def run():
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                nudger.cmd_hook_session_start(None)
            return buf.getvalue()
        self.assertIn("/ccpacer:setup", run())
        self.assertEqual(run(), "")


if __name__ == "__main__":
    unittest.main()
