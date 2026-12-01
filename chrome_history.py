#!/usr/bin/env python3
"""List your own Google Chrome browsing history, across every Profile.

Reads the History database of every Chrome Profile (Stable, Beta, Dev,
Canary) belonging to the current OS user, on Linux, macOS and Windows.
Everything stays local: databases are copied to a temp directory before
being read, and the originals are never touched.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import platform
import shlex
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

from rich.cells import cell_len
from rich.console import Console
from rich.markup import escape
from rich.prompt import Confirm, Prompt
from rich.table import Table

# Chrome stores times as microseconds since 1601-01-01 00:00:00 UTC.
CHROME_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)

# visit_source.source values. A Visit with no row there was browsed locally.
SOURCE_NAMES = {
    0: "synced",
    1: "local",
    2: "extension",
    3: "imported",
    4: "imported",
    5: "imported",
}
SOURCE_SYNCED = 0
SOURCE_LOCAL = 1


# --------------------------------------------------------------------------
# Time handling
# --------------------------------------------------------------------------

def chrome_to_datetime(raw: int) -> Optional[datetime]:
    """Convert a Chrome timestamp to an aware UTC datetime (None if unset)."""
    if not raw or raw <= 0:
        return None
    try:
        return CHROME_EPOCH + timedelta(microseconds=raw)
    except OverflowError:
        return None


def datetime_to_chrome(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = dt - CHROME_EPOCH
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def iso_utc(dt: Optional[datetime]) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else ""


def table_time(dt: Optional[datetime]) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else ""


def parse_when(text: str, end_of_day: bool = False) -> datetime:
    """Parse YYYY-MM-DD or an ISO datetime, as UTC.

    A bare date used as an upper bound includes that whole day.
    """
    try:
        if len(text) == 10:
            d = date.fromisoformat(text)
            dt = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
            return dt + timedelta(days=1) if end_of_day else dt
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid date {text!r}: use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS"
        )
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# Finding Chrome Profiles
# --------------------------------------------------------------------------

@dataclass
class Profile:
    channel: str
    directory: str          # folder name, e.g. "Default", "Profile 1"
    path: Path              # profile folder
    name: str = ""          # display name from Local State
    email: str = ""         # signed-in Google account, if any

    @property
    def label(self) -> str:
        base = self.name or self.directory
        return f"{base} ({self.email})" if self.email else base

    def names(self) -> set[str]:
        return {v.lower() for v in (self.directory, self.name, self.email, self.label) if v}


def select_profiles(profiles: list[Profile], terms: list[str]) -> list[Profile]:
    """Profiles matching any term: an exact folder/name/email match wins,
    otherwise a case-insensitive substring match."""
    chosen: list[Profile] = []
    for term in terms:
        wanted = term.lower()
        hits = [p for p in profiles if wanted in p.names()]
        if not hits:
            hits = [p for p in profiles
                    if any(wanted in n for n in p.names())]
        chosen += [p for p in hits if p not in chosen]
    return chosen


def user_data_dirs(system: str, home: Path, env: dict) -> list[tuple[str, Path]]:
    """Candidate Chrome user-data directories as (channel, path) pairs."""
    if system == "Windows":
        base = Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
        root = base / "Google"
        return [
            ("Stable", root / "Chrome" / "User Data"),
            ("Beta", root / "Chrome Beta" / "User Data"),
            ("Dev", root / "Chrome Dev" / "User Data"),
            ("Canary", root / "Chrome SxS" / "User Data"),
        ]
    if system == "Darwin":
        root = home / "Library" / "Application Support" / "Google"
        return [
            ("Stable", root / "Chrome"),
            ("Beta", root / "Chrome Beta"),
            ("Dev", root / "Chrome Dev"),
            ("Canary", root / "Chrome Canary"),
        ]
    config = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
    flatpak = home / ".var" / "app" / "com.google.Chrome" / "config"
    return [
        ("Stable", config / "google-chrome"),
        ("Beta", config / "google-chrome-beta"),
        ("Dev", config / "google-chrome-unstable"),
        ("Stable (Flatpak)", flatpak / "google-chrome"),
    ]


def _read_local_state(user_data: Path) -> dict:
    try:
        with open(user_data / "Local State", encoding="utf-8") as fh:
            return json.load(fh).get("profile", {}).get("info_cache", {}) or {}
    except (OSError, ValueError, AttributeError):
        return {}


def discover_profiles(candidates: Iterable[tuple[str, Path]]) -> list[Profile]:
    """Every Profile folder that has a History database."""
    found: list[Profile] = []
    for channel, user_data in candidates:
        if not user_data.is_dir():
            continue
        info = _read_local_state(user_data)
        try:
            entries = sorted(p for p in user_data.iterdir() if p.is_dir())
        except OSError:
            continue
        for entry in entries:
            if not (entry / "History").is_file():
                continue
            meta = info.get(entry.name, {}) if isinstance(info, dict) else {}
            found.append(
                Profile(
                    channel=channel,
                    directory=entry.name,
                    path=entry,
                    name=str(meta.get("name") or ""),
                    email=str(meta.get("user_name") or ""),
                )
            )
    return found


# --------------------------------------------------------------------------
# Reading History
# --------------------------------------------------------------------------

class ProfileUnreadable(Exception):
    pass


def open_history_copy(profile: Profile, tmp_root: Path) -> sqlite3.Connection:
    """Copy History (+ WAL/SHM) to a temp dir and open the copy."""
    dest_dir = Path(tempfile.mkdtemp(dir=tmp_root))
    source = profile.path / "History"
    try:
        for suffix in ("", "-wal", "-shm", "-journal"):
            src = source.with_name(source.name + suffix)
            if src.is_file():
                shutil.copy2(src, dest_dir / src.name)
    except PermissionError:
        raise ProfileUnreadable("locked or permission denied (close Chrome and retry)")
    except OSError as exc:
        raise ProfileUnreadable(f"cannot copy history: {exc.strerror or exc}")
    conn = None
    try:
        conn = sqlite3.connect(str(dest_dir / "History"))
        conn.execute("SELECT 1 FROM urls LIMIT 1")
    except sqlite3.Error as exc:
        if conn is not None:
            conn.close()
        raise ProfileUnreadable(f"not a readable Chrome history database: {exc}")
    return conn


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@dataclass
class Filters:
    since: Optional[datetime] = None
    until: Optional[datetime] = None
    search: Optional[str] = None
    local_only: bool = False
    limit: int = 50   # 0 = unlimited


def fetch_visits(conn: sqlite3.Connection, f: Filters) -> list[dict]:
    has_sources = _has_table(conn, "visit_source")
    source_expr = "COALESCE(vs.source, 1)" if has_sources else "1"
    join = "LEFT JOIN visit_source vs ON vs.id = v.id" if has_sources else ""
    where, params = [], []
    if f.since:
        where.append("v.visit_time >= ?")
        params.append(datetime_to_chrome(f.since))
    if f.until:
        where.append("v.visit_time < ?")
        params.append(datetime_to_chrome(f.until))
    if f.search:
        where.append("(u.url LIKE ? ESCAPE '\\' OR u.title LIKE ? ESCAPE '\\')")
        params += [_like(f.search)] * 2
    if f.local_only:
        where.append(f"{source_expr} != {SOURCE_SYNCED}")
    sql = (
        f"SELECT v.visit_time, u.title, u.url, {source_expr} "
        f"FROM visits v JOIN urls u ON u.id = v.url {join} "
        + (f"WHERE {' AND '.join(where)} " if where else "")
        + "ORDER BY v.visit_time DESC"
    )
    if f.limit:
        sql += " LIMIT ?"
        params.append(f.limit)
    rows = []
    for raw, title, url, source in conn.execute(sql, params):
        rows.append(
            {
                "raw": raw,
                "time": chrome_to_datetime(raw),
                "title": title or "",
                "url": url or "",
                "source": SOURCE_NAMES.get(source, "unknown"),
            }
        )
    return rows


def fetch_url_entries(conn: sqlite3.Connection, f: Filters) -> list[dict]:
    where, params = [], []
    if f.search:
        where.append("(u.url LIKE ? ESCAPE '\\' OR u.title LIKE ? ESCAPE '\\')")
        params += [_like(f.search)] * 2
    if f.local_only and _has_table(conn, "visit_source"):
        # Recount from Visits, leaving out synced ones.
        sql = (
            "SELECT u.title, u.url, COUNT(v.id), MAX(v.visit_time) "
            "FROM urls u JOIN visits v ON v.url = u.id "
            "LEFT JOIN visit_source vs ON vs.id = v.id "
            "WHERE COALESCE(vs.source, 1) != 0 "
        )
        if where:
            sql += "AND " + " AND ".join(where) + " "
        sql += "GROUP BY u.id"
        having = []
        if f.since:
            having.append("MAX(v.visit_time) >= ?")
            params.append(datetime_to_chrome(f.since))
        if f.until:
            having.append("MAX(v.visit_time) < ?")
            params.append(datetime_to_chrome(f.until))
        if having:
            sql += " HAVING " + " AND ".join(having)
    else:
        if f.since:
            where.append("u.last_visit_time >= ?")
            params.append(datetime_to_chrome(f.since))
        if f.until:
            where.append("u.last_visit_time < ?")
            params.append(datetime_to_chrome(f.until))
        sql = "SELECT u.title, u.url, u.visit_count, u.last_visit_time FROM urls u "
        if where:
            sql += "WHERE " + " AND ".join(where)
    sql += " ORDER BY 4 DESC"
    if f.limit:
        sql += " LIMIT ?"
        params.append(f.limit)
    return [
        {
            "raw": raw,
            "time": chrome_to_datetime(raw),
            "title": title or "",
            "url": url or "",
            "visit_count": count,
        }
        for title, url, count, raw in conn.execute(sql, params)
    ]


@dataclass
class Result:
    rows: list[dict]
    read: list[Profile]
    skipped: list[tuple[Profile, str]]


def collect(profiles: list[Profile], f: Filters, urls_mode: bool) -> Result:
    """Read every Profile, merge newest-first, and apply the limit."""
    rows: list[dict] = []
    read: list[Profile] = []
    skipped: list[tuple[Profile, str]] = []
    with tempfile.TemporaryDirectory(prefix="chrome-history-") as tmp:
        for profile in profiles:
            try:
                conn = open_history_copy(profile, Path(tmp))
                try:
                    fetch = fetch_url_entries if urls_mode else fetch_visits
                    for row in fetch(conn, f):
                        row["profile"] = profile.label
                        row["profile_dir"] = profile.directory
                        row["channel"] = profile.channel
                        rows.append(row)
                finally:
                    conn.close()
                read.append(profile)
            except ProfileUnreadable as exc:
                skipped.append((profile, str(exc)))
            except sqlite3.Error as exc:
                skipped.append((profile, f"database error: {exc}"))
    rows.sort(key=lambda r: r["raw"], reverse=True)
    if f.limit:
        rows = rows[: f.limit]
    return Result(rows, read, skipped)


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

VISIT_FIELDS = ["time", "raw_timestamp", "profile", "profile_dir", "channel",
                "source", "title", "url"]
URL_FIELDS = ["last_visit_time", "raw_timestamp", "profile", "profile_dir",
              "channel", "visit_count", "title", "url"]


def _flat_rows(rows: list[dict], urls_mode: bool) -> list[dict]:
    out = []
    for r in rows:
        base = {
            "raw_timestamp": r["raw"],
            "profile": r["profile"],
            "profile_dir": r["profile_dir"],
            "channel": r["channel"],
            "title": r["title"],
            "url": r["url"],
        }
        if urls_mode:
            base["last_visit_time"] = iso_utc(r["time"])
            base["visit_count"] = r["visit_count"]
        else:
            base["time"] = iso_utc(r["time"])
            base["source"] = r["source"]
        out.append(base)
    return out


def render_csv(rows: list[dict], urls_mode: bool) -> str:
    fields = URL_FIELDS if urls_mode else VISIT_FIELDS
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(_flat_rows(rows, urls_mode))
    return buf.getvalue()


def render_json(rows: list[dict], urls_mode: bool) -> str:
    return json.dumps(_flat_rows(rows, urls_mode), indent=2, ensure_ascii=False) + "\n"


def _title_url_widths(avail: int, title_need: int, url_need: int) -> tuple[int, int]:
    """Split the width left over for the title and URL columns."""
    avail = max(avail, 24)
    if title_need + url_need <= avail:
        return max(title_need, 5), max(url_need, 5)
    title_cap = max(12, int(avail * 0.4))
    url_cap = avail - title_cap
    if title_need < title_cap:
        return max(title_need, 5), avail - max(title_need, 5)
    if url_need < url_cap:
        return avail - max(url_need, 5), max(url_need, 5)
    return title_cap, url_cap


def build_table(rows: list[dict], urls_mode: bool, full: bool,
                width: int = 120) -> Table:
    table = Table(show_lines=False, header_style="bold", expand=False)
    time_w = 19
    table.add_column("last visit" if urls_mode else "time", no_wrap=True,
                     style="cyan", min_width=time_w, max_width=time_w)
    fixed = time_w
    columns = 4
    if urls_mode:
        count_w = max(6, *(len(str(r["visit_count"])) for r in rows))
        table.add_column("visits", justify="right", no_wrap=True,
                         min_width=count_w, max_width=count_w)
        fixed += count_w
        columns += 1
    profile_w = max(7, min(24, max(cell_len(r["profile"]) for r in rows)))
    table.add_column("profile", no_wrap=True, min_width=profile_w, max_width=profile_w)
    fixed += profile_w
    # Each column costs 3 cells of border/padding, plus one closing border.
    avail = width - fixed - (3 * columns + 1)
    if full:
        table.add_column("title", overflow="fold")
        table.add_column("url", style="blue", overflow="fold")
    else:
        title_w, url_w = _title_url_widths(
            avail,
            max(cell_len(r["title"]) for r in rows),
            max(cell_len(r["url"]) for r in rows),
        )
        table.add_column("title", no_wrap=True, overflow="ellipsis",
                         min_width=title_w, max_width=title_w)
        table.add_column("url", style="blue", no_wrap=True, overflow="ellipsis",
                         min_width=url_w, max_width=url_w)
    for r in rows:
        cells = [table_time(r["time"])]
        if urls_mode:
            cells.append(str(r["visit_count"]))
        cells += [r["profile"], r["title"], r["url"]]
        table.add_row(*cells)
    return table


def render_table(rows: list[dict], urls_mode: bool, full: bool,
                 console: Console) -> None:
    if not rows:
        console.print("No matching history.")
        return
    console.print(build_table(rows, urls_mode, full, console.width))
    if urls_mode:
        label = "URL entry" if len(rows) == 1 else "URL entries"
    else:
        label = "visit" if len(rows) == 1 else "visits"
    console.print(f"{len(rows)} {label}", style="dim")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="chrome_history",
        description="List your Google Chrome history across every Profile "
                    "(read locally; nothing leaves your machine).",
    )
    p.add_argument("-i", "--interactive", action="store_true",
                   help="answer questions step by step (profiles, what to get, "
                        "date range, where to save); other filter flags are ignored")
    p.add_argument("--list-profiles", action="store_true",
                   help="list the Chrome Profiles found (use --format json for "
                        "machine-readable output) and exit")
    p.add_argument("--since", type=lambda s: parse_when(s), metavar="DATE",
                   help="only on/after this date (UTC): YYYY-MM-DD or ISO datetime")
    p.add_argument("--until", type=lambda s: parse_when(s, end_of_day=True),
                   metavar="DATE",
                   help="only before the end of this date (UTC)")
    p.add_argument("--profile", action="append", default=[], metavar="NAME",
                   help="only Profiles matching NAME (folder, name or email; "
                        "repeatable)")
    p.add_argument("--search", metavar="TEXT",
                   help="only entries whose URL or title contains TEXT")
    p.add_argument("--limit", type=int, default=50, metavar="N",
                   help="max rows to show (default 50; 0 = no limit)")
    p.add_argument("--urls", action="store_true",
                   help="show the URL Entry summary instead of individual Visits")
    p.add_argument("--format", choices=["table", "csv", "json"], default="table",
                   help="output format (default: table)")
    p.add_argument("--output", metavar="FILE",
                   help="write to FILE instead of the terminal")
    p.add_argument("--local-only", action="store_true",
                   help="hide Visits synced from your other devices")
    p.add_argument("--full", action="store_true",
                   help="table: wrap long titles/URLs instead of truncating")
    p.add_argument("--data-dir", action="append", default=[], metavar="PATH",
                   help="read this Chrome user-data directory instead of the "
                        "default locations (repeatable)")
    return p


def write_private(path: str, text: str) -> None:
    """Write text readable by the owner only."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# --------------------------------------------------------------------------
# Plan: what to read and where it goes (built from flags or from questions)
# --------------------------------------------------------------------------

@dataclass
class Job:
    urls_mode: bool
    fmt: str = "table"
    output: Optional[str] = None


@dataclass
class Plan:
    profiles: list[Profile]
    filters: Filters
    jobs: list[Job]
    full: bool = False


class Cancelled(Exception):
    pass


def _ask(console: Console, text: str, **kwargs) -> str:
    try:
        return Prompt.ask(text, console=console, **kwargs)
    except (EOFError, KeyboardInterrupt):
        raise Cancelled


def _choose(console: Console, title: str, options: list[str], default: int = 1) -> int:
    console.print(f"\n[bold]{escape(title)}[/bold]")
    for number, option in enumerate(options, 1):
        console.print(f"  {number}) {escape(option)}")
    answer = _ask(console, "Choose", choices=[str(n) for n in range(1, len(options) + 1)],
                  default=str(default), show_choices=False)
    return int(answer)


def _choose_profiles(console: Console, profiles: list[Profile]) -> list[Profile]:
    if len(profiles) == 1:
        console.print(f"\nUsing the only Profile found: {escape(profiles[0].label)}")
        return profiles
    console.print("\n[bold]Which Profiles?[/bold]")
    for number, profile in enumerate(profiles, 1):
        console.print(f"  {number}) {escape(profile.label)}  "
                      f"[dim]{escape(profile.channel)} / {escape(profile.directory)}[/dim]")
    while True:
        answer = _ask(console, "Numbers like 1,3 or 'all'", default="all").strip().lower()
        if answer in ("all", "a", "*"):
            return profiles
        try:
            picks = sorted({int(x) for x in answer.replace(" ", "").split(",") if x})
        except ValueError:
            picks = []
        if picks and all(1 <= n <= len(profiles) for n in picks):
            return [profiles[n - 1] for n in picks]
        console.print("[red]Enter numbers from the list, separated by commas, or 'all'.[/red]")


def _ask_date(console: Console, text: str, end_of_day: bool) -> Optional[datetime]:
    while True:
        answer = _ask(console, text, default="", show_default=False).strip()
        if not answer:
            return None
        try:
            return parse_when(answer, end_of_day=end_of_day)
        except argparse.ArgumentTypeError as exc:
            console.print(f"[red]{escape(str(exc))}[/red]")


def _ask_int(console: Console, text: str, default: int) -> int:
    while True:
        answer = _ask(console, text, default=str(default)).strip()
        if answer.isdigit():
            return int(answer)
        console.print("[red]Enter a whole number (0 means no limit).[/red]")


def _file_jobs(urls_modes: list[bool], fmt: str, path: str) -> list[Job]:
    """One file per kind of data; with two kinds the name gets a suffix."""
    if len(urls_modes) == 1:
        return [Job(urls_modes[0], fmt, path)]
    stem, ext = os.path.splitext(path)
    return [Job(m, fmt, f"{stem}_{'urls' if m else 'visits'}{ext}") for m in urls_modes]


def equivalent_command(plan: Plan, all_profiles: list[Profile], data_dirs: list[str]) -> list[str]:
    """The flags that reproduce a plan, one command per job."""
    base = ["python", "chrome_history.py"]
    for d in data_dirs:
        base += ["--data-dir", d]
    if len(plan.profiles) != len(all_profiles):
        dirs = [p.directory for p in all_profiles]
        if len(set(dirs)) != len(dirs):
            return []   # folder names alone would be ambiguous
        for p in plan.profiles:
            base += ["--profile", p.directory]
    f = plan.filters
    if f.since:
        base += ["--since", iso_utc(f.since).replace("T00:00:00Z", "")]
    if f.until:
        base += ["--until", iso_utc(f.until)]
    if f.search:
        base += ["--search", f.search]
    if f.local_only:
        base.append("--local-only")
    base += ["--limit", str(f.limit)]
    commands = []
    for job in plan.jobs:
        cmd = list(base)
        if job.urls_mode:
            cmd.append("--urls")
        if job.fmt != "table":
            cmd += ["--format", job.fmt]
        if job.output:
            cmd += ["--output", job.output]
        commands.append(shlex.join(cmd))
    return commands


def interactive_plan(profiles: list[Profile], console: Console,
                     data_dirs: list[str], now: Optional[datetime] = None) -> Plan:
    """Ask the questions and return the Plan. Raises Cancelled on Ctrl-C/EOF/no."""
    now = now or datetime.now(timezone.utc)
    console.print("[bold]Chrome history[/bold]  [dim](read locally; nothing is uploaded)[/dim]")
    chosen = _choose_profiles(console, profiles)

    what = _choose(console, "What do you want?", [
        "Visits: every time a page was opened (url, title, time)",
        "URL entries: one row per page, with visit count and last visit",
        "Everything: both of the above",
    ])
    urls_modes = {1: [False], 2: [True], 3: [False, True]}[what]

    span = _choose(console, "How far back?", [
        "Everything", "Last 24 hours", "Last 7 days", "Last 30 days", "Custom dates"])
    since = until = None
    days = {2: 1, 3: 7, 4: 30}.get(span)
    if days:
        since = now - timedelta(days=days)
    elif span == 5:
        console.print("\nDates are UTC: YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS. Leave blank for no limit.")
        since = _ask_date(console, "From", end_of_day=False)
        until = _ask_date(console, "Until (that whole day is included)", end_of_day=True)

    search = _ask(console, "\nOnly pages whose URL or title contains (blank = everything)",
                  default="", show_default=False).strip() or None
    try:
        include_synced = Confirm.ask(
            "Include visits synced from your other devices?", default=True, console=console)
    except (EOFError, KeyboardInterrupt):
        raise Cancelled

    dest = _choose(console, "Where should the results go?", [
        "Show in the terminal", "Save to a file"])
    if dest == 1:
        limit = _ask_int(console, "How many rows per table (0 = all)", 50)
        jobs = [Job(m) for m in urls_modes]
    else:
        fmt = {1: "csv", 2: "json"}[_choose(console, "File format?", ["CSV", "JSON"])]
        while True:
            path = _ask(console, "File name", default=f"chrome_history.{fmt}").strip()
            jobs = _file_jobs(urls_modes, fmt, path)
            existing = [j.output for j in jobs if os.path.exists(j.output)]
            if not existing:
                break
            try:
                if Confirm.ask(f"{', '.join(existing)} already exists. Overwrite?",
                               default=False, console=console):
                    break
            except (EOFError, KeyboardInterrupt):
                raise Cancelled
        limit = _ask_int(console, "Max rows per file (0 = all)", 0)

    plan = Plan(chosen, Filters(since, until, search, not include_synced, limit), jobs)

    console.print("\n[bold]Ready:[/bold]")
    console.print(f"  Profiles: {escape(', '.join(p.label for p in plan.profiles))}")
    for job in jobs:
        kind = "URL entries" if job.urls_mode else "Visits"
        target = job.output or "the terminal"
        console.print(f"  {kind} -> {escape(target)}")
    for command in equivalent_command(plan, profiles, data_dirs):
        console.print(f"  [dim]same thing later: {escape(command)}[/dim]", soft_wrap=True)
    try:
        if not Confirm.ask("Run it?", default=True, console=console):
            raise Cancelled
    except (EOFError, KeyboardInterrupt):
        raise Cancelled
    return plan


def run_plan(plan: Plan, out, err_console: Console) -> int:
    result = None
    for index, job in enumerate(plan.jobs):
        result = collect(plan.profiles, plan.filters, job.urls_mode)
        if job.fmt == "csv":
            text = render_csv(result.rows, job.urls_mode)
        elif job.fmt == "json":
            text = render_json(result.rows, job.urls_mode)
        else:
            buf = io.StringIO()
            if job.output:
                console = Console(file=buf, width=140, color_system=None, highlight=False)
            else:
                console = Console(file=out, highlight=False)
                if len(plan.jobs) > 1:
                    console.print(("\n" if index else "")
                                  + ("URL entries" if job.urls_mode else "Visits"),
                                  style="bold")
            render_table(result.rows, job.urls_mode, plan.full, console)
            text = buf.getvalue() if job.output else None

        if job.output:
            write_private(job.output, text)
            err_console.print(f"Wrote {len(result.rows)} rows to {escape(job.output)}")
        elif text is not None:
            out.write(text)

    assert result is not None
    err_console.print(f"Read {len(result.read)} of {len(plan.profiles)} profile(s).",
                      style="dim")
    for profile, reason in result.skipped:
        err_console.print(f"  skipped {profile.channel}/{profile.directory}: {reason}",
                          style="yellow")
    return 0 if result.read else 1


def main(argv: Optional[list[str]] = None, *, stdout=None, stderr=None) -> int:
    args = build_parser().parse_args(argv)
    out = stdout or sys.stdout
    err_console = Console(file=stderr or sys.stderr, highlight=False)

    if args.limit < 0:
        err_console.print("--limit must be 0 or greater")
        return 2

    if args.data_dir:
        candidates = [("Custom", Path(d).expanduser()) for d in args.data_dir]
    else:
        candidates = user_data_dirs(platform.system(), Path.home(), dict(os.environ))
    all_profiles = discover_profiles(candidates)
    if not all_profiles:
        err_console.print("No Chrome profiles found.")
        return 1

    if args.list_profiles:
        if args.format == "json":
            out.write(json.dumps([
                {"label": p.label, "name": p.name, "email": p.email,
                 "directory": p.directory, "channel": p.channel}
                for p in all_profiles], indent=2, ensure_ascii=False) + "\n")
        else:
            table = Table(header_style="bold")
            for col in ("profile", "folder", "channel"):
                table.add_column(col)
            for prof in all_profiles:
                table.add_row(prof.label, prof.directory, prof.channel)
            Console(file=out, highlight=False).print(table)
        return 0

    if args.interactive:
        try:
            plan = interactive_plan(all_profiles, err_console, args.data_dir)
        except Cancelled:
            err_console.print("\nCancelled. Nothing was read or written.")
            return 1
        plan.full = args.full
    else:
        profiles = select_profiles(all_profiles, args.profile) if args.profile else all_profiles
        if not profiles:
            err_console.print("No Chrome profiles found matching "
                              + ", ".join(repr(t) for t in args.profile) + ".")
            return 1
        plan = Plan(
            profiles,
            Filters(args.since, args.until, args.search, args.local_only, args.limit),
            [Job(args.urls, args.format, args.output)],
            args.full,
        )
    return run_plan(plan, out, err_console)


if __name__ == "__main__":
    sys.exit(main())
