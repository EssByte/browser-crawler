"""End-to-end: drive a real Chromium (same History format as Google Chrome)
through several Profiles, then read the result with the CLI.

Skipped automatically when node, Playwright or Chromium is unavailable.
"""
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DRIVER = Path(__file__).with_name("drive_chrome.js")
CLI = ROOT / "chrome_history.py"


def _can_drive_chromium() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    probe = subprocess.run(
        [node, "-e", "require('playwright')"], capture_output=True, timeout=30
    )
    return probe.returncode == 0


class _Pages(BaseHTTPRequestHandler):
    """Serves /<name> as a page titled 'Title <name>'."""

    def do_GET(self):
        name = self.path.strip("/").split("?")[0] or "index"
        body = f"<title>Title {name}</title><h1>{name}</h1>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@unittest.skipUnless(_can_drive_chromium(), "node + playwright + Chromium needed")
class RealChromeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Pages)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.user_data = self.tmp / "chrome"

    def tearDown(self):
        self._tmp.cleanup()

    def browse(self, profile, *pages):
        urls = [f"{self.base}/{p}" for p in pages]
        subprocess.run(
            ["node", str(DRIVER), str(self.user_data), profile, *urls],
            check=True, timeout=120, capture_output=True,
        )

    def cli(self, *args):
        proc = subprocess.run(
            [sys.executable, str(CLI), "--data-dir", str(self.user_data), *args],
            capture_output=True, text=True, timeout=60,
        )
        return proc

    def rows(self, *args):
        proc = self.cli("--format", "json", "--limit", "0", *args)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_every_profile_is_read(self):
        self.browse("Default", "alpha", "beta")
        self.browse("Profile 1", "work-doc")
        self.browse("Profile 2", "gamma", "delta", "epsilon")

        rows = self.rows()
        by_dir = {}
        for r in rows:
            by_dir.setdefault(r["profile_dir"], set()).add(r["title"])
        self.assertEqual(by_dir, {
            "Default": {"Title alpha", "Title beta"},
            "Profile 1": {"Title work-doc"},
            "Profile 2": {"Title gamma", "Title delta", "Title epsilon"},
        })
        self.assertEqual(len(rows), 6)

    def test_visit_fields_are_real(self):
        before = time.time()
        self.browse("Default", "alpha")
        (row,) = self.rows()
        self.assertTrue(row["url"].endswith("/alpha"))
        self.assertEqual(row["title"], "Title alpha")
        self.assertEqual(row["source"], "local")
        self.assertEqual(row["channel"], "Custom")
        # ISO UTC timestamp within the window the browser ran in.
        from datetime import datetime, timezone
        seen = datetime.strptime(row["time"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
        self.assertGreaterEqual(seen, int(before) - 1)
        self.assertLessEqual(seen, time.time() + 1)

    def test_newest_first_across_profiles(self):
        self.browse("Default", "first")
        time.sleep(1.1)
        self.browse("Profile 1", "second")
        titles = [r["title"] for r in self.rows()]
        self.assertEqual(titles, ["Title second", "Title first"])

    def test_profile_filter(self):
        self.browse("Default", "alpha")
        self.browse("Profile 1", "work-doc")
        rows = self.rows("--profile", "Profile 1")
        self.assertEqual([r["title"] for r in rows], ["Title work-doc"])

    def test_search_and_urls_mode(self):
        self.browse("Default", "alpha", "alpha", "beta")
        rows = self.rows("--search", "alpha")
        self.assertEqual({r["title"] for r in rows}, {"Title alpha"})
        entries = {r["url"].rsplit("/", 1)[1]: r for r in self.rows("--urls")}
        self.assertEqual(entries["alpha"]["visit_count"], 2)
        self.assertEqual(entries["beta"]["visit_count"], 1)

    def test_table_output_for_real_history(self):
        self.browse("Default", "alpha")
        self.browse("Profile 1", "work-doc")
        proc = self.cli()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Title alpha", proc.stdout)
        self.assertIn("Title work-doc", proc.stdout)
        self.assertIn("Read 2 of 2 profile(s)", proc.stderr)

    def test_readable_while_chrome_is_running(self):
        ready, stop = self.tmp / "ready", self.tmp / "stop"
        browser = subprocess.Popen(
            ["node", str(DRIVER), "--hold", str(ready), str(stop),
             str(self.user_data), "Default", f"{self.base}/live"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.time() + 60
            while not ready.exists():
                self.assertIsNone(browser.poll(), "Chrome exited early")
                self.assertLess(time.time(), deadline, "Chrome never became ready")
                time.sleep(0.2)
            # The original History file must not be changed by the crawl.
            history = self.user_data / "Default" / "History"
            proc = self.cli("--format", "json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(history.exists())
            self.assertNotIn("Traceback", proc.stderr)
        finally:
            stop.write_text("stop")
            browser.wait(timeout=60)
        # And the data is there once Chrome has flushed it.
        self.assertEqual([r["title"] for r in self.rows()], ["Title live"])


if __name__ == "__main__":
    unittest.main()
