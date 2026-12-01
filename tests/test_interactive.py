"""Interactive mode, driven with scripted answers (no real terminal)."""
import csv
import io
import json
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import chrome_history as ch  # noqa: E402
from test_chrome_history import Base  # noqa: E402


class InteractiveBase(Base):
    def interact(self, answers, *extra):
        """Run `-i` with these answers. Returns (exit code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("builtins.input", side_effect=list(answers)):
            code = ch.main(["--data-dir", str(self.root), "-i", *extra],
                           stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()

    def target(self, name):
        return str(Path(self._tmp.name) / name)


class InteractiveFlowTests(InteractiveBase):
    def test_everything_to_csv_files(self):
        target = self.target("all.csv")
        code, out, err = self.interact([
            "all",      # profiles
            "3",        # everything: visits + URL entries
            "1",        # all time
            "",         # no search text
            "y",        # include synced
            "2",        # save to a file
            "1",        # CSV
            target,     # file name
            "",         # max rows: default (all)
            "y",        # run it
        ])
        self.assertEqual(code, 0, err)
        visits = Path(self.target("all_visits.csv"))
        urls = Path(self.target("all_urls.csv"))
        self.assertTrue(visits.exists() and urls.exists())
        with open(visits, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 5)                   # every Visit, both Profiles
        self.assertEqual({r["profile_dir"] for r in rows}, {"Default", "Profile 1"})
        with open(urls, newline="", encoding="utf-8") as fh:
            self.assertEqual(len(list(csv.DictReader(fh))), 4)
        if os.name == "posix":
            self.assertEqual(visits.stat().st_mode & 0o777, 0o600)
        self.assertIn("same thing later", err)

    def test_one_profile_search_json_file(self):
        target = self.target("out.json")
        code, _, err = self.interact([
            "2",        # second Profile only
            "1",        # visits
            "1", "Bravo", "y",
            "2", "2", target, "0", "y",
        ])
        self.assertEqual(code, 0, err)
        rows = json.loads(Path(target).read_text(encoding="utf-8"))
        self.assertEqual([r["title"] for r in rows], ["Bravo ünï"])

    def test_terminal_table_with_custom_dates_and_no_synced(self):
        code, out, err = self.interact([
            "all", "1",
            "5", "2026-11-01", "2026-11-03",    # custom range
            "", "n",                            # no search, exclude synced
            "1", "10", "y",                     # terminal, 10 rows
        ])
        self.assertEqual(code, 0, err)
        self.assertIn("Alpha", out)
        self.assertNotIn("Synced", out)
        self.assertNotIn("Bravo", out)          # 11-04 is after the range
        self.assertIn("2 visits", out)

    def test_single_profile_skips_the_profile_question(self):
        import shutil
        shutil.rmtree(self.root / "Profile 1")
        code, _, err = self.interact(["1", "1", "", "y", "1", "5", "y"])
        self.assertEqual(code, 0, err)
        self.assertIn("Using the only Profile found", err)


class InteractiveRobustnessTests(InteractiveBase):
    def test_bad_answers_are_asked_again(self):
        code, out, err = self.interact([
            "9", "x", "1",                       # profiles: bad, bad, ok
            "1",
            "5", "not-a-date", "2026-11-01", "", # custom: bad date, then ok, no until
            "", "y",
            "1", "abc", "5", "y",                # limit: bad, ok
        ])
        self.assertEqual(code, 0, err)
        self.assertIn("Enter numbers from the list", err)
        self.assertIn("invalid date", err)
        self.assertIn("Enter a whole number", err)
        self.assertIn("Alpha", out)

    def test_declining_runs_nothing(self):
        target = self.target("never.csv")
        code, _, err = self.interact(["all", "1", "1", "", "y", "2", "1", target, "", "n"])
        self.assertEqual(code, 1)
        self.assertIn("Cancelled", err)
        self.assertFalse(Path(target).exists())

    def test_input_ending_cancels_cleanly(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("builtins.input", side_effect=EOFError):
            code = ch.main(["--data-dir", str(self.root), "-i"], stdout=out, stderr=err)
        self.assertEqual(code, 1)
        self.assertIn("Cancelled", err.getvalue())
        self.assertEqual(out.getvalue(), "")

    def test_existing_file_is_not_overwritten_without_consent(self):
        existing = Path(self.target("keep.csv"))
        existing.write_text("precious")
        other = self.target("new.csv")
        code, _, err = self.interact([
            "all", "1", "1", "", "y", "2", "1",
            str(existing), "n",      # name taken, refuse overwrite
            other, "", "y",          # pick another name
        ])
        self.assertEqual(code, 0, err)
        self.assertEqual(existing.read_text(), "precious")
        self.assertTrue(Path(other).exists())


class PlanHelperTests(InteractiveBase):
    def profiles(self):
        return ch.discover_profiles([("Custom", self.root)])

    def test_relative_range_uses_now(self):
        now = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
        out = io.StringIO()
        console = ch.Console(file=out, highlight=False)
        with mock.patch("builtins.input", side_effect=[
                "all", "1", "3", "", "y", "1", "50", "y"]):
            plan = ch.interactive_plan(self.profiles(), console, [], now=now)
        self.assertEqual(plan.filters.since, datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc))
        self.assertIsNone(plan.filters.until)

    def test_equivalent_command_reproduces_the_plan(self):
        profiles = self.profiles()
        plan = ch.Plan([profiles[1]],
                       ch.Filters(search="a b", local_only=True, limit=0),
                       [ch.Job(True, "csv", "x.csv")])
        (cmd,) = ch.equivalent_command(plan, profiles, ["/some dir"])
        self.assertEqual(cmd, "python chrome_history.py --data-dir '/some dir' "
                              "--profile 'Profile 1' --search 'a b' --local-only "
                              "--limit 0 --urls --format csv --output x.csv")

    def test_select_profiles_prefers_exact_match(self):
        from chrome_history import Profile, select_profiles
        ps = [Profile("S", d, Path(d)) for d in ("Profile 1", "Profile 10", "Default")]
        self.assertEqual([p.directory for p in select_profiles(ps, ["Profile 1"])], ["Profile 1"])
        self.assertEqual([p.directory for p in select_profiles(ps, ["profile"])],
                         ["Profile 1", "Profile 10"])
        self.assertEqual([p.directory for p in select_profiles(ps, ["default", "Profile 10"])],
                         ["Default", "Profile 10"])

    def test_repeated_profile_flag(self):
        out, err = io.StringIO(), io.StringIO()
        code = ch.main(["--data-dir", str(self.root), "--profile", "Default",
                        "--profile", "Work", "--format", "json", "--limit", "0"],
                       stdout=out, stderr=err)
        self.assertEqual(code, 0)
        self.assertEqual({r["profile_dir"] for r in json.loads(out.getvalue())},
                         {"Default", "Profile 1"})


if __name__ == "__main__":
    unittest.main()
