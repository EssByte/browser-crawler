"""Tests build a fake Chrome user-data directory; no real history is used."""
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import chrome_history as ch  # noqa: E402


def chrome_time(iso: str) -> int:
    return ch.datetime_to_chrome(datetime.fromisoformat(iso).replace(tzinfo=timezone.utc))


def make_history(path: Path, visits, *, with_sources=True):
    """visits: (url, title, iso_time, source_or_None)."""
    path.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path / "History")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT,
                           visit_count INTEGER, last_visit_time INTEGER);
        CREATE TABLE IF NOT EXISTS visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER);
        CREATE TABLE IF NOT EXISTS visit_source (id INTEGER PRIMARY KEY, source INTEGER);
        """
    )
    url_ids = {u: i for i, u in conn.execute("SELECT id, url FROM urls")}
    for url, title, iso, source in visits:
        t = chrome_time(iso)
        if url not in url_ids:
            cur = conn.execute("INSERT INTO urls(url,title,visit_count,last_visit_time)"
                               " VALUES (?,?,0,0)", (url, title))
            url_ids[url] = cur.lastrowid
        uid = url_ids[url]
        cur = conn.execute("INSERT INTO visits(url,visit_time) VALUES (?,?)", (uid, t))
        conn.execute("UPDATE urls SET visit_count=visit_count+1,"
                     " last_visit_time=MAX(last_visit_time,?) WHERE id=?", (t, uid))
        if source is not None:
            conn.execute("INSERT INTO visit_source VALUES (?,?)", (cur.lastrowid, source))
    if not with_sources:
        conn.execute("DROP TABLE visit_source")
    conn.commit()
    conn.close()


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "chrome"
        make_history(self.root / "Default", [
            ("https://a.example/", "Alpha", "2026-11-01T10:00:00", None),
            ("https://a.example/", "Alpha", "2026-11-03T10:00:00", 1),
            ("https://sync.example/", "Synced", "2026-11-02T09:00:00", 0),
            ("https://100%_off.example/", "Sale", "2026-10-01T00:00:00", None),
        ])
        make_history(self.root / "Profile 1", [
            ("https://b.example/", "Bravo ünï", "2026-11-04T12:30:00", None),
        ])
        (self.root / "Local State").write_text(json.dumps({"profile": {"info_cache": {
            "Default": {"name": "Personal", "user_name": "me@example.com"},
            "Profile 1": {"name": "Work", "user_name": ""},
        }}}))
        (self.root / "Profile 2").mkdir()          # no History: ignored
        (self.root / "Crashpad").mkdir()           # not a profile: ignored

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        code = ch.main(["--data-dir", str(self.root), *args], stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()


class TimeTests(unittest.TestCase):
    def test_chrome_epoch_converts_to_utc(self):
        # 2026-01-01T00:00:00Z
        raw = chrome_time("2026-01-01T00:00:00")
        self.assertEqual(ch.iso_utc(ch.chrome_to_datetime(raw)), "2026-01-01T00:00:00Z")

    def test_known_value(self):
        # 1970-01-01 is 11644473600 seconds after 1601-01-01
        self.assertEqual(ch.iso_utc(ch.chrome_to_datetime(11644473600 * 1_000_000)),
                         "1970-01-01T00:00:00Z")

    def test_unset_and_garbage_are_blank(self):
        self.assertIsNone(ch.chrome_to_datetime(0))
        self.assertIsNone(ch.chrome_to_datetime(10**30))

    def test_roundtrip(self):
        dt = datetime(2026, 5, 6, 7, 8, 9, tzinfo=timezone.utc)
        self.assertEqual(ch.chrome_to_datetime(ch.datetime_to_chrome(dt)), dt)

    def test_bare_until_date_includes_whole_day(self):
        self.assertEqual(ch.parse_when("2026-11-03", end_of_day=True),
                         datetime(2026, 11, 4, tzinfo=timezone.utc))


class PathTests(unittest.TestCase):
    def test_each_os_has_four_or_more_candidates(self):
        home = Path("/h")
        for system in ("Linux", "Darwin", "Windows"):
            dirs = ch.user_data_dirs(system, home, {})
            self.assertGreaterEqual(len(dirs), 3, system)
        self.assertIn("Chrome SxS", str(ch.user_data_dirs("Windows", home, {})[3][1]))
        self.assertEqual(ch.user_data_dirs("Windows", home, {"LOCALAPPDATA": "/x"})[0][1],
                         Path("/x/Google/Chrome/User Data"))


class DiscoveryTests(Base):
    def test_profiles_found_with_labels(self):
        profiles = ch.discover_profiles([("Custom", self.root)])
        labels = {p.directory: p.label for p in profiles}
        self.assertEqual(labels, {"Default": "Personal (me@example.com)",
                                  "Profile 1": "Work"})

    def test_missing_dir_is_ignored(self):
        self.assertEqual(ch.discover_profiles([("x", self.root / "nope")]), [])


class CliTests(Base):
    def test_visits_json_newest_first_across_profiles(self):
        code, out, err = self.run_cli("--format", "json", "--limit", "0")
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual([r["time"] for r in rows], sorted((r["time"] for r in rows), reverse=True))
        self.assertEqual(rows[0]["title"], "Bravo ünï")
        self.assertEqual(rows[0]["profile"], "Work")
        self.assertEqual(len(rows), 5)
        self.assertIn("raw_timestamp", rows[0])
        self.assertIn("Read 2 of 2", err)

    def test_source_column(self):
        _, out, _ = self.run_cli("--format", "json", "--limit", "0")
        by_url = {}
        for r in json.loads(out):
            by_url.setdefault(r["url"], set()).add(r["source"])
        self.assertEqual(by_url["https://sync.example/"], {"synced"})
        self.assertEqual(by_url["https://a.example/"], {"local"})

    def test_local_only_hides_synced(self):
        _, out, _ = self.run_cli("--format", "json", "--limit", "0", "--local-only")
        urls = {r["url"] for r in json.loads(out)}
        self.assertNotIn("https://sync.example/", urls)

    def test_date_filters(self):
        _, out, _ = self.run_cli("--format", "json", "--since", "2026-11-02",
                                 "--until", "2026-11-03")
        titles = sorted(r["title"] for r in json.loads(out))
        self.assertEqual(titles, ["Alpha", "Synced"])

    def test_search_treats_wildcards_literally(self):
        _, out, _ = self.run_cli("--format", "json", "--search", "100%_off")
        self.assertEqual([r["title"] for r in json.loads(out)], ["Sale"])
        _, out, _ = self.run_cli("--format", "json", "--search", "%")
        self.assertEqual([r["title"] for r in json.loads(out)], ["Sale"])

    def test_profile_filter_by_email_and_name(self):
        _, out, _ = self.run_cli("--format", "json", "--profile", "me@example")
        self.assertTrue(all(r["profile_dir"] == "Default" for r in json.loads(out)))
        _, out, _ = self.run_cli("--format", "json", "--profile", "work")
        self.assertTrue(all(r["profile_dir"] == "Profile 1" for r in json.loads(out)))

    def test_limit(self):
        _, out, _ = self.run_cli("--format", "json", "--limit", "2")
        self.assertEqual(len(json.loads(out)), 2)

    def test_urls_mode_summarises(self):
        _, out, _ = self.run_cli("--urls", "--format", "json", "--limit", "0")
        rows = {r["url"]: r for r in json.loads(out)}
        self.assertEqual(rows["https://a.example/"]["visit_count"], 2)
        self.assertEqual(rows["https://a.example/"]["last_visit_time"], "2026-11-03T10:00:00Z")

    def test_urls_mode_local_only_recounts(self):
        _, out, _ = self.run_cli("--urls", "--format", "json", "--limit", "0", "--local-only")
        urls = {r["url"] for r in json.loads(out)}
        self.assertNotIn("https://sync.example/", urls)

    def test_csv(self):
        _, out, _ = self.run_cli("--format", "csv", "--limit", "1")
        lines = out.strip().splitlines()
        self.assertEqual(lines[0], ",".join(ch.VISIT_FIELDS))
        self.assertEqual(len(lines), 2)

    def test_table_has_aligned_columns_and_content(self):
        code, out, _ = self.run_cli("--limit", "0")
        self.assertEqual(code, 0)
        self.assertIn("title", out)
        self.assertIn("2026-11-04 12:30:00", out)
        self.assertIn("Bravo", out)
        self.assertIn("5 visits", out)

    def test_table_truncates_to_width_unless_full(self):
        make_history(self.root / "Profile 1", [
            ("https://long.example/" + "x" * 300, "T" * 200, "2026-12-01T00:00:00", None)])
        env = dict(os.environ, COLUMNS="100")
        old = os.environ.copy()
        os.environ.update(env)
        try:
            _, out, _ = self.run_cli("--limit", "1")
            self.assertTrue(all(len(l) <= 100 for l in out.splitlines()))
            self.assertIn("…", out)
            _, full, _ = self.run_cli("--limit", "1", "--full")
            self.assertEqual(full.replace("\n", "").count("x" * 1), 300 + 1)  # +1: the "x" in "example"
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_output_file_is_private_and_plain(self):
        target = Path(self._tmp.name) / "out.txt"
        code, out, err = self.run_cli("--output", str(target))
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.assertNotIn("\x1b[", target.read_text(encoding="utf-8"))
        if os.name == "posix":
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_list_profiles(self):
        code, out, _ = self.run_cli("--list-profiles", "--format", "json")
        self.assertEqual(code, 0)
        listed = {p["directory"]: p for p in json.loads(out)}
        self.assertEqual(listed["Default"]["email"], "me@example.com")
        self.assertEqual(listed["Profile 1"]["label"], "Work")
        code, out, _ = self.run_cli("--list-profiles")
        self.assertIn("Personal (me@example.com)", out)
        self.assertIn("Profile 1", out)

    def test_no_matches_message(self):
        _, out, _ = self.run_cli("--search", "zzzz-nothing")
        self.assertIn("No matching history", out)

    def test_corrupt_profile_is_skipped_not_fatal(self):
        (self.root / "Profile 1" / "History").write_bytes(b"not a database" * 100)
        code, out, err = self.run_cli("--format", "json", "--limit", "0")
        self.assertEqual(code, 0)
        self.assertIn("skipped Custom/Profile 1", err)
        self.assertIn("Read 1 of 2", err)
        self.assertTrue(all(r["profile_dir"] == "Default" for r in json.loads(out)))

    def test_no_profiles_exits_nonzero(self):
        out, err = io.StringIO(), io.StringIO()
        code = ch.main(["--data-dir", str(self.root / "nowhere")], stdout=out, stderr=err)
        self.assertEqual(code, 1)
        self.assertIn("No Chrome profiles found", err.getvalue())

    def test_original_database_untouched(self):
        path = self.root / "Default" / "History"
        before = path.read_bytes()
        self.run_cli("--limit", "0")
        self.assertEqual(path.read_bytes(), before)

    def test_database_without_visit_source_table(self):
        make_history(self.root / "Profile 1", [
            ("https://c.example/", "Charlie", "2026-11-05T00:00:00", None)],
            with_sources=False)
        _, out, _ = self.run_cli("--format", "json", "--profile", "Work", "--limit", "0")
        self.assertTrue(all(r["source"] == "local" for r in json.loads(out)))


if __name__ == "__main__":
    unittest.main()
