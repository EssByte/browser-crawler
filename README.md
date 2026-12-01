# browser-crawler

A small CLI that lists your own Google Chrome browsing history across **every Chrome Profile**
(Stable, Beta, Dev, Canary), on Linux, macOS and Windows. Everything is read locally: each
History database is copied to a temp directory first, so Chrome's files are never touched, and
nothing is sent anywhere.

## Install

Python 3.9+ and [`rich`](https://github.com/Textualize/rich):

```bash
pip install -r requirements.txt
```

## Interactive mode

```bash
python chrome_history.py -i
```

Walks you through it: which Profiles, Visits / URL entries / everything, how far back, an
optional text filter, whether to include visits synced from other devices, and whether to show
the result in the terminal or save it as CSV or JSON (you pick the file name; existing files are
never overwritten without asking). It prints the equivalent command at the end so you can rerun
it without the questions. Ctrl-C at any point cancels without reading or writing anything.

## Usage

```bash
python chrome_history.py                      # newest 50 Visits, as a table
python chrome_history.py --limit 0            # everything
python chrome_history.py --search github --since 2026-11-01
python chrome_history.py --profile Work --profile Default   # folder, name or email; repeatable
python chrome_history.py --urls               # one row per URL with visit count
python chrome_history.py --local-only         # hide Visits synced from other devices
python chrome_history.py --format csv --output history.csv
python chrome_history.py --full               # wrap long titles/URLs instead of truncating
```

| Option | Meaning |
|---|---|
| `--since DATE`, `--until DATE` | `YYYY-MM-DD` or ISO datetime, in UTC. A bare `--until` date includes that whole day. |
| `-i`, `--interactive` | Ask the questions step by step (other filter flags are ignored). |
| `--list-profiles` | List the Profiles found (`--format json` for scripts) and exit. |
| `--profile NAME` | Only Profiles matching `NAME` by folder, display name or email (exact match first, else partial). Repeatable. |
| `--search TEXT` | Only entries whose URL or title contains `TEXT`. |
| `--limit N` | Max rows (default 50, `0` = no limit). |
| `--urls` | URL Entry summary (visit count, last visit) instead of individual Visits. |
| `--format table\|csv\|json` | Output format (default `table`). |
| `--output FILE` | Write to a file (owner-only permissions) instead of the terminal. |
| `--local-only` | Hide Visits synced from your other devices. |
| `--full` | Table: wrap instead of truncate. |
| `--data-dir PATH` | Read this Chrome user-data directory instead of the default locations (repeatable). |

Times are shown in UTC. CSV and JSON also include `raw_timestamp` (Chrome's microseconds since
1601-01-01) and a `source` column: `local`, `synced`, `extension` or `imported`.

## For AI agents

`.claude/skills/chrome-history/SKILL.md` teaches an agent how to run this tool: which questions to
ask the user, the non-interactive flags to use, and how to report back.

## Limits

- Incognito browsing is never stored by Chrome, and deleted history is gone: neither can appear.
- On Windows Chrome locks its History file while running. A locked Profile is skipped with a
  message; close Chrome and run again.
- Only the current OS user's Chrome Profiles are read.

## Tests

```bash
python -m unittest discover -s tests          # unit + end-to-end
python -m unittest tests/test_chrome_history.py   # unit only
```

- **Unit tests** build a fake Chrome directory; no real history is used.
- **End-to-end tests** (`tests/e2e/`) drive a real Chromium (same History format as Chrome)
  through several Profiles with Playwright, then read the result with the CLI, including while
  the browser is still running. They need `node` and `playwright` with Chromium installed and
  are skipped automatically otherwise.
