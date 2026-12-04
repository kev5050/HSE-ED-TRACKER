"""Northern Ireland: live emergency department waiting times from NI Direct.

NI Direct (the NI government site) publishes one page with every emergency
department and urgent care / minor injury unit in Northern Ireland, with
figures "provided by the HSC Trusts" and updated through the day:

  https://www.nidirect.gov.uk/articles/emergency-department-average-waiting-times

The page says each figure is the median time that patients currently waiting
have waited, from arrival to being seen by a clinician. Unlike the HSE
figures (people waiting for a bed at 8am), this IS a waiting time, but for
the department as a whole, not for any one patient: triage decides who goes
first.

Page layout (two sections, each a "Last updated: 9.44 am, Thursday 3 December
2026." line followed by a table):

  | Hospital/Unit                           | Opening hours           | Typical waiting time |
  | Mater Hospital<br>Emergency Department  | Open 24 hours every day | 230 mins             |

A wait can also read "Not Available" (or "Closed"); that is stored as blank.
robots.txt allows the page and asks for 10s between requests; we read it once
an hour.

data/ni/
  latest.json          newest reading of both tables (the site reads this)
  history/2026.csv     one row per unit per new "Last updated" time
  state.json           last run, errors, notes about the page
"""
from __future__ import annotations

import csv
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

# Kept separate from store.py so this job needs no PDF or browser packages.
DATA = Path(__file__).resolve().parent.parent / "data"


def slugify(name: str) -> str:
    s = name.lower().replace("&", "and").replace("'", "")
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")

URL = "https://www.nidirect.gov.uk/articles/emergency-department-average-waiting-times"
USER_AGENT = "HSE-ED-TRACKER (+https://github.com/kev5050/HSE-ED-TRACKER)"
LONDON = ZoneInfo("Europe/London")

NI = DATA / "ni"
HISTORY = NI / "history"
FIELDS = ["last_updated", "section", "unit_id", "name", "unit_type", "wait_mins", "status"]

MIN_EDS = 8              # 10 on the page in Dec 2026; fewer means the page changed
MAX_WAIT_MINS = 24 * 60  # anything above a day is a misread, not a wait
# The page refreshes through the day. We don't know yet whether it does
# overnight, so between 23:00 and 08:00 (NI time) allow longer before failing,
# rather than emailing every hour through the night.
STALE_AFTER = timedelta(hours=3)
STALE_AFTER_NIGHT = timedelta(hours=9)


def stale_after(now: datetime) -> timedelta:
    hour = now.astimezone(LONDON).hour
    return STALE_AFTER_NIGHT if hour >= 23 or hour < 8 else STALE_AFTER

# Which trust runs each unit. NI Direct doesn't say on the page; a unit that
# isn't listed here is still stored, with trust left blank and a note.
TRUSTS = {
    "mater-hospital": "Belfast",
    "royal-victoria-hospital": "Belfast",
    "royal-childrens-hospital": "Belfast",
    "antrim-area-hospital": "Northern",
    "causeway-area-hospital": "Northern",
    "mid-ulster-hospital": "Northern",
    "ulster-hospital": "South Eastern",
    "downe-hospital": "South Eastern",
    "lagan-valley-hospital": "South Eastern",
    "craigavon-area-hospital": "Southern",
    "daisy-hill-hospital": "Southern",
    "south-tyrone-hospital": "Southern",
    "altnagelvin-area-hospital": "Western",
    "south-west-acute-hospital": "Western",
    "omagh-hospital-and-primary-care-complex": "Western",
}
TOWNS = {
    "mater-hospital": "Belfast",
    "royal-victoria-hospital": "Belfast",
    "royal-childrens-hospital": "Belfast",
    "antrim-area-hospital": "Antrim",
    "causeway-area-hospital": "Coleraine",
    "mid-ulster-hospital": "Magherafelt",
    "ulster-hospital": "Dundonald",
    "downe-hospital": "Downpatrick",
    "lagan-valley-hospital": "Lisburn",
    "craigavon-area-hospital": "Craigavon",
    "daisy-hill-hospital": "Newry",
    "south-tyrone-hospital": "Dungannon",
    "altnagelvin-area-hospital": "Derry/Londonderry",
    "south-west-acute-hospital": "Enniskillen",
    "omagh-hospital-and-primary-care-complex": "Omagh",
}


@dataclass
class Unit:
    unit_id: str
    name: str
    unit_type: str          # as the page words it, e.g. "Emergency Department"
    section: str            # "ed" or "urgent"
    hours: str
    wait_mins: int | None   # None = "Not Available", closed or blank
    status: str             # the wait cell as published, e.g. "230 mins"
    phone: str = ""         # Phone First number where the page gives one
    trust: str | None = None
    town: str | None = None


@dataclass
class Reading:
    sections: dict[str, str]                 # section -> last updated, ISO with offset
    units: list[Unit] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"sections": self.sections, "units": [asdict(u) for u in self.units],
                "notes": self.notes}


# ---------------------------------------------------------------- parsing

class _Tables(HTMLParser):
    """Collects every <table> as rows of cell text (a <br> becomes a newline),
    plus the last "Last updated" text seen before each table."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: list[dict] = []
        self._text: list[str] = []          # running page text, for "Last updated"
        self._last_updated: str | None = None
        self._table = None
        self._row = None
        self._cell = None
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self._table = {"last_updated": self._last_updated, "rows": []}
        elif self._table is None:
            if tag in ("p", "div", "h2", "h3", "li", "br"):
                self._flush_text()
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = []
        elif self._cell is not None:
            self._cell.append("\n")

    def handle_endtag(self, tag):
        if tag == "table":
            self._depth -= 1
            if self._depth == 0 and self._table is not None:
                self.tables.append(self._table)
                self._table = None
        elif self._table is None:
            if tag in ("p", "div", "h2", "h3", "li"):
                self._flush_text()
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(_clean("".join(self._cell)))
            self._cell = None
        elif self._cell is not None and tag != "tr":
            self._cell.append("\n")        # name and type can sit in separate elements
        elif tag == "tr" and self._row is not None:
            if any(self._row):
                self._table["rows"].append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)
        elif self._table is None:
            self._text.append(data)

    def _flush_text(self):
        text = " ".join("".join(self._text).split())
        self._text = []
        if LAST_UPDATED_RE.search(text):
            self._last_updated = text


def _clean(s: str) -> str:
    lines = [" ".join(line.split()) for line in s.split("\n")]
    return "\n".join(line for line in lines if line)


LAST_UPDATED_RE = re.compile(
    r"last\s+updated:?\s*(\d{1,2})[.:](\d{2})\s*([ap])\.?m\.?,?\s*"
    r"(?:[A-Za-z]+day,?\s+)?(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+),?\s+(\d{4})",
    re.I)
MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}
WAIT_RE = re.compile(r"^(\d{1,4})\s*(?:mins?|minutes?)\.?$", re.I)
HOURS_MINS_RE = re.compile(r"^(\d{1,2})\s*(?:hrs?|hours?)\s*(?:(\d{1,2})\s*(?:mins?|minutes?))?\.?$", re.I)
# Where the page runs a unit's name and type together with nothing between
# them ("Downe HospitalUrgent Care Centre", seen 3 Dec 2026), the type starts
# at one of these.
TYPE_START_RE = re.compile(
    r"(?<=[a-z\u2019')])(?=(?:Emergency Department|Urgent [Cc]are|Minor Injur))")
PHONE_RE = re.compile(r"\(?\s*phone\s+first\s*:?\s*([0-9 ]{9,})\s*\)?", re.I)


def parse_last_updated(text: str) -> datetime:
    m = LAST_UPDATED_RE.search(text or "")
    if not m:
        raise ValueError(f"no 'Last updated' time in {text!r}")
    hour, minute, ampm, day, month, year = m.groups()
    hour = int(hour) % 12 + (12 if ampm.lower() == "p" else 0)
    mon = MONTHS.get(month.lower())
    if not mon:
        raise ValueError(f"unknown month {month!r}")
    return datetime(int(year), mon, int(day), hour, int(minute), tzinfo=LONDON)


def parse_wait(cell: str) -> int | None:
    s = cell.strip()
    if m := WAIT_RE.match(s):
        return int(m.group(1))
    if m := HOURS_MINS_RE.match(s):
        return int(m.group(1)) * 60 + int(m.group(2) or 0)
    return None


def _section_for(header: list[str], rows: list[list[str]]) -> str | None:
    head = " ".join(header).lower()
    if "hospital" not in head or "wait" not in head:
        return None
    types = " ".join(r[0] for r in rows).lower()
    return "ed" if "emergency department" in types else "urgent"


def parse_page(html: str) -> Reading:
    """Read both tables. Raises ValueError if the page isn't laid out as expected."""
    p = _Tables()
    p.feed(html)
    p.close()
    sections: dict[str, str] = {}
    units: list[Unit] = []
    notes: list[str] = []
    for t in p.tables:
        rows = t["rows"]
        if len(rows) < 2:
            continue
        header, body = rows[0], rows[1:]
        section = _section_for(header, body)
        if section is None:
            continue
        if section in sections:
            raise ValueError(f"two '{section}' tables on the page")
        sections[section] = parse_last_updated(t["last_updated"] or "").isoformat()
        for r in body:
            if len(r) < 3:
                raise ValueError(f"row with {len(r)} cells: {r!r}")
            # The Phone First number can sit after the name or on its own line.
            cell = r[0]
            phone = ""
            if m := PHONE_RE.search(cell):
                phone = " ".join(m.group(1).split())
                cell = PHONE_RE.sub("", cell)
            first = [line.strip() for line in cell.split("\n") if line.strip()]
            if len(first) == 1 and (m := TYPE_START_RE.search(first[0])):
                first = [first[0][:m.start()].strip(), first[0][m.start():].strip()]
            if not first:
                raise ValueError(f"row with no unit name: {r!r}")
            name = first[0]
            unit_type = " ".join(first[1:]).strip()
            uid = slugify(name.replace("\u2019", "'").replace("\u2018", "'"))
            wait_cell = r[-1].strip()
            wait = parse_wait(wait_cell)
            if wait is None and re.search(r"\d", wait_cell):
                raise ValueError(f"can't read the wait for {name}: {wait_cell!r}")
            if wait is not None and not 0 <= wait <= MAX_WAIT_MINS:
                raise ValueError(f"wait for {name} out of range: {wait}")
            if uid not in TRUSTS:
                notes.append(f"new unit on the page, trust unknown: {name} "
                             f"(cell read as {first!r})")
            units.append(Unit(uid, name, unit_type, section, " ".join(r[1].split()),
                              wait, wait_cell, phone, TRUSTS.get(uid), TOWNS.get(uid)))
    return Reading(sections, units, notes)


def validate(reading: Reading, now: datetime | None = None) -> list[str]:
    """Problems that mean this reading must not be stored."""
    now = now or datetime.now(timezone.utc)
    problems = []
    if "ed" not in reading.sections:
        problems.append("no emergency department table found")
    eds = [u for u in reading.units if u.section == "ed"]
    if len(eds) < MIN_EDS:
        problems.append(f"only {len(eds)} emergency departments (expected {MIN_EDS}+)")
    ids = [(u.section, u.unit_id) for u in reading.units]
    if len(ids) != len(set(ids)):
        problems.append("a unit is listed twice")
    if eds and all(u.wait_mins is None for u in eds):
        problems.append("no emergency department has a waiting time")
    for section, ts in reading.sections.items():
        if datetime.fromisoformat(ts) > now + timedelta(minutes=15):
            problems.append(f"'{section}' last updated is in the future: {ts}")
    return problems


# ---------------------------------------------------------------- storage

def fetch_page() -> str:
    import requests
    r = requests.get(URL, headers={"User-Agent": USER_AGENT}, timeout=60)
    r.raise_for_status()
    return r.text


def _history_keys(path: Path) -> set[tuple[str, str]]:
    if not path.exists():
        return set()
    with path.open(newline="") as f:
        return {(row["section"], row["last_updated"]) for row in csv.DictReader(f)}


def store(reading: Reading, fetched_at: datetime) -> int:
    """Write latest.json; append each section to history once per "Last updated".
    Returns how many history rows were added."""
    HISTORY.mkdir(parents=True, exist_ok=True)
    added = 0
    for section, ts in sorted(reading.sections.items()):
        path = HISTORY / f"{ts[:4]}.csv"
        if (section, ts) in _history_keys(path):
            continue
        new_file = not path.exists()
        with path.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            if new_file:
                w.writeheader()
            for u in reading.units:
                if u.section != section:
                    continue
                w.writerow({"last_updated": ts, "section": section, "unit_id": u.unit_id,
                            "name": u.name, "unit_type": u.unit_type,
                            "wait_mins": "" if u.wait_mins is None else u.wait_mins,
                            "status": u.status})
                added += 1
    latest = {
        "source": "NI Direct, figures provided by the HSC Trusts",
        "source_url": URL,
        "measure": "Median wait of patients currently waiting, from arrival to being "
                   "seen by a clinician (as published by NI Direct)",
        "fetched_at": fetched_at.isoformat(timespec="seconds"),
        **reading.to_dict(),
    }
    (NI / "latest.json").write_text(json.dumps(latest, indent=1, ensure_ascii=False) + "\n")
    return added


def load_state() -> dict:
    p = NI / "state.json"
    return json.loads(p.read_text()) if p.exists() else {}


def save_state(state: dict) -> None:
    NI.mkdir(parents=True, exist_ok=True)
    (NI / "state.json").write_text(json.dumps(state, indent=1, ensure_ascii=False) + "\n")


def run(html: str | None = None, now: datetime | None = None) -> int:
    """Fetch, check and store one reading. Returns an exit code: 1 if the page
    couldn't be read, failed a check, or hasn't been updated in stale_after()."""
    now = now or datetime.now(timezone.utc)
    state = load_state()
    state["last_run"] = now.isoformat(timespec="seconds")
    try:
        reading = parse_page(html if html is not None else fetch_page())
        problems = validate(reading, now)
    except Exception as e:  # noqa: BLE001 - any failure must be recorded and reported
        reading, problems = None, [f"couldn't read the page: {e!r}"[:500]]
    if problems:
        for p in problems:
            print(f"  PROBLEM {p}")
        state["errors"] = (state.get("errors", []) + [
            {"at": now.isoformat(timespec="seconds"), "error": "; ".join(problems)}])[-50:]
        save_state(state)
        return 1
    added = store(reading, now)
    state["notes"] = sorted(set(state.get("notes", [])) | set(reading.notes))[-50:]
    state["last_ok"] = now.isoformat(timespec="seconds")
    save_state(state)
    eds = [u for u in reading.units if u.section == "ed"]
    print(f"done: {len(reading.units)} units ({len(eds)} EDs), {added} history rows added, "
          f"last updated {reading.sections}")
    for n in reading.notes:
        print(f"  note: {n}")
    newest = max(datetime.fromisoformat(ts) for ts in reading.sections.values())
    limit = stale_after(now)
    if now - newest > limit:
        print(f"STALE: NI Direct last updated {newest.isoformat()}, over {limit} ago")
        return 1
    return 0


if __name__ == "__main__":
    # `python -m edtracker.ni` needs only `requests`; `python -m edtracker ni`
    # does the same but loads the whole tool (PDF and browser packages).
    import sys
    sys.exit(run())
