# HSE ED Tracker

Reads the HSE's daily *Urgent and Emergency Care* figures (8am trolley counts
for every hospital with an ED), turns them into clean data, and keeps a history so each hospital can be compared
to its own normal.

**What the data is (and isn't):** the HSE report counts admitted patients waiting
on trolleys for a bed, plus delayed discharges and surge beds. It does **not**
say how long a walk-in patient waits to be seen. The site should present it as
"how busy is this ED today vs usual", not as a wait time.

## How it works

```
HSE Power BI dashboard ──► dashboard.py ──► checks ──► store.py
                                                         │
              data/history/2026.csv  ◄──────────────────┤
              data/latest.json       ◄── what the website reads
              data/hospitals.json    ◄── every hospital + has_ed flag
```

- **Source**: since 27 Nov 2026 the HSE no longer publishes a daily PDF. The
  same 8am figures are on a public Power BI dashboard, linked from
  [the HSE report page](https://www2.hse.ie/services/urgent-emergency-care-report/)
  ("View the report on a desktop device"). Its dataset (`fact_sbar`) has one row
  per hospital per day back to 2023, so a missed day can be fetched later.
- **Reading it**: `dashboard.py` opens the dashboard in a headless browser
  (Playwright), as any visitor would, then asks the dashboard's own data service
  for the `fact_sbar` rows using the same request format the page uses. Nothing
  is read off the screen, so there is no OCR and no rounding. ED trolleys are
  total minus ward, as on the dashboard.
- **Checks**: a day is stored only if it has 25+ hospitals, no hospital listed
  twice and no negative numbers. Region and national totals are summed from the
  hospitals. Quirks in the HSE's own figures (one hospital's count left blank,
  more over-75s waiting 24h than people waiting 24h) are stored as published -
  nothing is guessed - and listed in `state.json` under `dashboard.data_notes`.
- **Every day**: each run re-reads the last 7 days (picking up HSE corrections
  and days a run missed). Days the HSE has no figures for are listed under
  `dashboard.missing_days` in `state.json`; the HSE's own dataset has gaps
  (e.g. 28 Oct - 3 Nov 2026).
- **Accuracy check (1 Dec 2026)**: for 5-26 Nov the dashboard matched the
  figures parsed from the HSE PDFs on about 99% of values (delayed transfers and
  24h waits on all of them). The few differences look like later HSE corrections.
  The PDF-era history was replaced with dashboard figures from 1 Oct 2026, which
  also fixes 16 and 21 Nov (stored from a 14:00 re-issue, not the 8am count).
- **Not on the dashboard**: the 13 hospitals without an ED (Cappagh, NRH, etc.),
  which the PDF listed for delayed transfers only. National delayed transfers
  are therefore lower than in the PDF (e.g. 511 vs 594 on 26 Nov).
- **Old PDFs**: `fetch.py` / `parse.py` still read the old PDF format for the
  `parse` and `ingest` commands, in case the HSE brings it back.

## Running locally

```bash
git clone <your repo> && cd hse-ed-tracker
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium    # headless browser for the dashboard
python -m pytest -q                      # tests should all pass (no browser needed)
python -m edtracker update               # read the last 7 days from the dashboard
```

## If it breaks

GitHub emails you when a run fails. Usual causes:
- **"STALE: the HSE dashboard has no figures for ..."**: after 14:00 UTC today's
  8am figures still aren't there (or yesterday's are missing). Open the
  [HSE report page](https://www2.hse.ie/services/urgent-emergency-care-report/)
  and the dashboard. If the dashboard also lacks them, the HSE is late and the
  next run catches up. If the HSE has moved to a different dashboard or format,
  update `edtracker/dashboard.py`.
- **"ERROR reading the HSE dashboard"**: the page or its data service changed
  (e.g. the HSE rebuilt the dashboard, or renamed `fact_sbar` or its columns).
  Check `SOURCE_COLUMNS` and `TABLE` in `edtracker/dashboard.py`.
- **"PROBLEM ..."**: a day failed a check and was not stored. The message says why.

### Running it on GitHub

`.github/workflows/update.yml` runs five times a day (09:17-21:17 UTC), commits
any new data, and is free on a public repo. Trigger a run from the repo's
**Actions** tab → *Fetch HSE report* → *Run workflow*. To refill a range of
days, use *Backfill history*.

The website is published by `.github/workflows/pages.yml`, which needs GitHub
Pages turned on: **Settings → Pages → Source: GitHub Actions**, then enable the
*Publish site* workflow in the Actions tab.

## Commands

| Command | What it does |
|---|---|
| `python -m edtracker update` | Read the last 7 days from the dashboard (what the schedule runs) |
| `python -m edtracker backfill 2026-10-01 [end]` | Read a date range from the dashboard (back to 2023) |
| `python -m edtracker ingest file.pdf ...` | Add old-format PDFs you downloaded by hand |
| `python -m edtracker parse file.pdf` | Print what the PDF parser reads (debugging) |
| `python -m edtracker rebuild` | Regenerate `latest.json` / `hospitals.json` |

## Data columns

| Column | Meaning (HSE definition, paraphrased) |
|---|---|
| `ed_trolleys` | Admitted patients on trolleys in the ED waiting for a bed |
| `ward_trolleys` | Admitted patients on trolleys on a ward waiting for a bed |
| `total_trolleys` | ED + ward |
| `surge_in_use` | Additional capacity (surge beds) open in the morning |
| `delayed_transfers` | Patients medically fit to leave but still in a bed (as of midnight) |
| `waiting_over_24h` | Trolley patients waiting more than 24 hours |
| `over75_over_24h` | Of those, patients aged 75+ |

Blank = the HSE left that figure blank. Every row since 1 Oct 2026 is the 8am
count from the dashboard, which only covers hospitals with an ED.

## Website

`site/` is whichED, design B "One clear answer". It's plain HTML, CSS and JS with
no build step, and it loads nothing from other sites.

- `data/locations.json`: every ED and HSE Injury Unit, with age limits, Eircode,
  map point, Injury Unit hours and the HSE page each came from. Hand-maintained.
  **A wrong age here can send a child to a hospital that won't treat them.**
- `site/places.json`: towns, suburbs and Eircode areas, searched on the device.
- `data/latest.json` and `data/history.json`: written by the fetch job.
- Sources and rules: [docs/site-data.md](docs/site-data.md).

`.github/workflows/pages.yml` publishes the site to GitHub Pages on every change
and after every fetch, once Pages is switched on for the repo.

Preview locally, then open http://localhost:8000:

```bash
mkdir -p _site/data
cp -r site/* _site/
cp data/latest.json data/history.json data/locations.json _site/data/
python -m http.server -b 127.0.0.1 -d _site
```

Check it in Chrome. Run this after any change to `site/` or `data/locations.json`:

```bash
pip install playwright
python checks/site_check.py check-output
```

## Before a public launch

- A clinician checks the age list, the "Where should I go?" wording and the
  Northern Ireland note in border counties.
- Re-check every HSE page in `data/locations.json`.
- Then remove the `noindex` line in `site/index.html`.

## Next up

- Bring back "Use my location" and "A less busy option", paused in the first
  version, once both use road times worked out in advance (docs/site-data.md).
- National "busier than usual today" view.
- Private EDs, survey and cookie-free visitor counts.
- A more reliable fetch schedule: GitHub drops many scheduled runs.
- Same-time and same-weekday comparison once there is enough history.

## Northern Ireland (live waits)

NI Direct publishes live waiting times for every emergency department and urgent
care / minor injury unit in Northern Ireland, with figures provided by the HSC
Trusts: <https://www.nidirect.gov.uk/articles/emergency-department-average-waiting-times>.
Each figure is the median wait of people waiting at that moment, from arrival to
being seen by a clinician.

- **Reading it**: `python -m edtracker ni` (`edtracker/ni.py`) reads the page's two
  tables and their "Last updated" times. Plain HTTP, no browser. robots.txt allows
  the page (crawl delay 10s); the job reads it once an hour.
- **Checks**: 8+ emergency departments, no unit listed twice, every wait readable
  (a wait we can't read fails the run, never a guess), "Not Available" stored as
  blank. A unit we haven't seen before is kept, with its trust left blank and a
  note in `data/ni/state.json`.
- **Output**: `data/ni/latest.json` (the site's `ni.html` reads it) and
  `data/ni/history/{year}.csv`, one row per unit each time NI Direct's
  "Last updated" changes.
- **Schedule**: `.github/workflows/ni.yml`, hourly at :41. It fails (email) if the
  page can't be read, fails a check, or hasn't been updated for 3 hours. On a PR
  that changes the reader, it reads the real page and checks it, without committing.
- **Trusts and towns** for each unit are listed in `ni.py` (`TRUSTS`, `TOWNS`).

