---
name: chrome-history
description: Read the user's own Google Chrome history (url, title, timestamp) across every Chrome Profile with chrome_history.py. Use when the user wants to list, search, summarise or export their browsing history, or choose which Profiles to read.
---

# Chrome history

`chrome_history.py` at the repo root reads the current OS user's Chrome Profiles on the machine it runs on, locally. Vocabulary from `CONTEXT.md`: a **Visit** is one page opening with its own timestamp; a **URL Entry** is one distinct page with its visit count and last visit; a **Profile** is one Chrome profile (what "account" means here).

The history is the user's private data. Keep it on this machine: results go to stdout or an owner-only file, and the conversation gets a summary plus a few sample rows unless the user asks for the full listing.

## Steps

1. **Settle the request.** Five decisions shape the command. Ask the user (one `AskUserQuestion` round) for any they have not already stated, offering the default first:
   - **Profiles**: all (default), or a chosen few.
   - **What**: Visits (default), URL Entries, or both.
   - **How far back**: everything (default), last 24 hours / 7 days / 30 days, or custom dates.
   - **Text filter**: none (default), or words in the URL or title.
   - **Destination**: the terminal (default, 50 rows), or a CSV/JSON file at a path they name, all rows.

2. **Check the setup.** Run `python -c "import rich"`; if it fails, `pip install -r requirements.txt`. Run `python chrome_history.py --list-profiles --format json` to see the Profiles. When it reports `No Chrome profiles found`, this machine has no Chrome data: tell the user to run the tool on their own computer, or pass their Chrome user-data directory with `--data-dir`.

3. **Run with flags.** Run non-interactively: `-i` waits for typed answers an agent cannot give. `python chrome_history.py --help` lists every flag. Common shapes:

   ```bash
   python chrome_history.py                                     # newest 50 Visits, all Profiles
   python chrome_history.py --profile Work --search github --since 2026-11-01
   python chrome_history.py --urls --limit 0 --format csv --output urls.csv
   python chrome_history.py --format csv --limit 0 --output visits.csv   # everything
   ```

   For "both Visits and URL Entries", run twice: once plain, once with `--urls`, to two file names. Add `--local-only` when the user wants to leave out visits synced from their other devices.

4. **Report back.** Done means all of: the exit code is 0, the output file exists (`ls -l`) and its row count equals the `Wrote N rows` line, every `skipped` Profile in stderr is accounted for to the user, and the user has the file path or the summary they asked for.

## Reading the output

- Visit columns: `time` (UTC, ISO 8601), `raw_timestamp` (Chrome microseconds since 1601), `profile`, `profile_dir`, `channel`, `source` (`local`, `synced`, `extension`, `imported`), `title`, `url`.
- URL Entry columns: `last_visit_time`, `raw_timestamp`, `visit_count`, then the same Profile, title and url columns.
- Stdout carries the data and stderr carries the summary, so `--format csv` or `json` pipes cleanly.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `skipped ... locked or permission denied` | Chrome holds the file (Windows). Ask the user to close Chrome, then rerun. |
| Newest visits missing | Chrome writes history to disk every few seconds; rerun shortly after. |
| Incognito or deleted pages missing | Chrome never stores them; they cannot be recovered. |
| `--profile X` matches nothing | Run `--list-profiles` and use the folder name (`Profile 1`), display name or email. An exact match wins over a partial one. |
| Times look off by hours | Output is UTC; `--since` and `--until` are UTC too. |

## For humans

`python chrome_history.py -i` asks the same five questions in a terminal and then runs the command.
