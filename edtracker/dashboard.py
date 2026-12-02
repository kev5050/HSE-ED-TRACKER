"""Read the HSE's daily Urgent and Emergency Care figures from its Power BI dashboard.

On 27 November 2026 the HSE stopped publishing the daily PDF. The same 8am
figures now appear on a public Power BI dashboard, linked from
https://www2.hse.ie/services/urgent-emergency-care-report/ .

The dashboard's dataset (table `fact_sbar`) holds one row per hospital per day,
going back to 2023, so missed days can be fetched later.

How we read it: a headless browser opens the public dashboard like any visitor.
We then ask the dashboard's own data service for the `fact_sbar` rows, using
the same request format the page itself uses. Nothing is read off the screen,
so there is no OCR or rounding.
"""
from __future__ import annotations

import copy
import json
import re
from datetime import date, datetime, timedelta, timezone

import requests

from .parse import Report, Row

REPORT_PAGE = "https://www2.hse.ie/services/urgent-emergency-care-report/"
# The "View the report on a desktop device" link, as of 1 Dec 2026. Only used
# if the HSE page can't be read; the page link is preferred because it would
# follow any change the HSE makes.
FALLBACK_URL = ("https://app.powerbi.com/view?r=eyJrIjoiNzM2ODcyZDQtMjRiNC00YzNlLWEzZjUtN2YxNDY3"
                "YTNkY2Q0IiwidCI6IjVmNjdkNGNjLTVjOTAtNDAyZC05ZDZmLWFhZjIzYTRhNWM4MSIsImMiOjh9")
POWERBI_LINK_RE = re.compile(r'href="(https://app\.powerbi\.com/view\?r=[^"]+)"')

TABLE = "fact_sbar"
# Dashboard column -> our column. ED trolleys = total - ward (see to_reports).
SOURCE_COLUMNS = {
    "TimeTotal_8am": "total_trolleys",
    "Ward_Trolleys_In_Use_8am": "ward_trolleys",
    "AdditionalCapacityOpen_Morning": "surge_in_use",
    "DTOC_Total": "delayed_transfers",
    "over24hrs8am": "waiting_over_24h",
    "Over75Greater24hr8am": "over75_over_24h",
}
SELECT = ["Date", "Hospital", "Hospital_Group_Name", *SOURCE_COLUMNS]
SNAPSHOT_TIME = "08:00"      # every figure on the dashboard is the 8am count
MIN_HOSPITALS = 25           # 29 hospitals with an ED report daily (Dec 2026)


class DashboardError(RuntimeError):
    pass


def report_url() -> str:
    """The dashboard link from the HSE page, or the known link if that fails."""
    try:
        r = requests.get(REPORT_PAGE, timeout=30,
                         headers={"User-Agent": "hse-ed-tracker (open-data project)"})
        r.raise_for_status()
        links = POWERBI_LINK_RE.findall(r.text)
        if links:
            return links[0].replace("&amp;", "&")
        print("  no Power BI link on the HSE page; using the known link")
    except requests.RequestException as e:
        print(f"  HSE page unavailable ({e}); using the known link")
    return FALLBACK_URL


# ---------- Power BI response decoding ----------

def decode(result: dict) -> list[dict]:
    """Turn one Power BI 'querydata' result into a list of {column: value} rows.

    Power BI compresses rows: 'R' is a bitmask of columns repeated from the
    previous row, 'Ø' a bitmask of nulls, and text columns may be indexes into
    'ValueDicts'. Dates (type 7) are epoch milliseconds.
    """
    data = result["result"]["data"]
    names = [s["Name"].split(".", 1)[-1] for s in data["descriptor"]["Select"]]
    ds = data["dsr"]["DS"][0]
    if ds.get("RT"):
        raise DashboardError("dashboard returned a partial result (more rows than one page)")
    dicts = ds.get("ValueDicts", {})
    schema, prev, out = None, [None] * len(names), []
    for raw in ds["PH"][0].get("DM0", []):
        schema = raw.get("S", schema)
        repeat, nulls, values = raw.get("R", 0), raw.get("Ø", 0), iter(raw.get("C", []))
        row = []
        for i, col in enumerate(schema):
            if repeat >> i & 1:
                v = prev[i]
            elif nulls >> i & 1:
                v = None
            else:
                v = next(values)
                if "DN" in col and isinstance(v, int):
                    v = dicts[col["DN"]][v]
                elif col.get("T") == 7 and isinstance(v, (int, float)):
                    v = datetime.fromtimestamp(v / 1000, timezone.utc).date().isoformat()
            row.append(v)
        prev = row
        out.append(dict(zip(names, row)))
    return out


def build_query(template: dict, start: date, end: date) -> dict:
    """A querydata body for fact_sbar rows between two dates (inclusive),
    built on a request the page itself sent (keeps its modelId and version)."""
    body = copy.deepcopy(template)
    body["queries"] = body["queries"][:1]
    q = body["queries"][0]
    q.pop("CacheKey", None)
    q.get("ApplicationContext", {}).pop("Sources", None)

    def col(prop):
        return {"Column": {"Expression": {"SourceRef": {"Source": "f"}}, "Property": prop},
                "Name": f"{TABLE}.{prop}"}

    def date_cond(kind, d):
        return {"Condition": {"Comparison": {
            "ComparisonKind": kind,  # 2 = >=, 4 = <=
            "Left": {"Column": {"Expression": {"SourceRef": {"Source": "f"}}, "Property": "Date"}},
            "Right": {"Literal": {"Value": f"datetime'{d.isoformat()}T00:00:00'"}}}}}

    query = {
        "Version": 2,
        "From": [{"Name": "f", "Entity": TABLE, "Type": 0}],
        "Select": [col(c) for c in SELECT],
        "Where": [date_cond(2, start), date_cond(4, end)],
    }
    q["Query"]["Commands"] = [{"SemanticQueryDataShapeCommand": {
        "Query": query,
        "Binding": {"Primary": {"Groupings": [{"Projections": list(range(len(SELECT)))}]},
                    "DataReduction": {"DataVolume": 4, "Primary": {"Window": {"Count": 30000}}},
                    "Version": 1},
    }}]
    return body


CHUNK_DAYS = 365             # 365 x 29 rows stays well under the 30000-row page


def fetch_rows(start: date, end: date, url: str | None = None) -> list[dict]:
    """Open the dashboard in a headless browser and return fact_sbar rows."""
    return [row for res in fetch_results(start, end, url) for row in decode(res)]


def date_chunks(start: date, end: date, days: int = CHUNK_DAYS) -> list[tuple[date, date]]:
    chunks = []
    while start <= end:
        stop = min(end, start + timedelta(days=days - 1))
        chunks.append((start, stop))
        start = stop + timedelta(days=1)
    return chunks


def fetch_results(start: date, end: date, url: str | None = None) -> list[dict]:
    """Raw Power BI results for fact_sbar rows between two dates, one per
    chunk of CHUNK_DAYS (a single query returns at most 30000 rows)."""
    from playwright.sync_api import sync_playwright  # only the fetch needs a browser

    url = url or report_url()
    captured: dict = {}

    def on_request(req):
        if "/public/reports/querydata" in req.url and "url" not in captured:
            captured.update(url=req.url, headers=req.headers, body=req.post_data)

    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.on("request", on_request)
            page.goto(url, wait_until="domcontentloaded", timeout=90_000)
            for _ in range(60):                 # wait up to ~60s for the first data call
                if captured:
                    break
                page.wait_for_timeout(1000)
            if not captured:
                raise DashboardError(f"dashboard never asked for data: {url}")
            headers = {k: v for k, v in captured["headers"].items()
                       if k.lower() in ("content-type", "accept", "activityid", "requestid")
                       or k.lower().startswith("x-powerbi")}
            template = json.loads(captured["body"])
            for chunk_start, chunk_end in date_chunks(start, end):
                body = build_query(template, chunk_start, chunk_end)
                status, text = page.evaluate(
                    """async ([u, h, b]) => {
                           const r = await fetch(u, {method: 'POST', headers: h, body: b});
                           return [r.status, await r.text()];
                       }""",
                    [captured["url"], headers, json.dumps(body)])
                if status != 200:
                    raise DashboardError(f"dashboard data request failed: HTTP {status}: {text[:200]}")
                res = json.loads(text)["results"][0]
                if "DS" not in res.get("result", {}).get("data", {}).get("dsr", {}):
                    raise DashboardError(f"dashboard returned no data: {text[:300]}")
                results.append(res)
        finally:
            browser.close()
    return results


# ---------- rows -> reports ----------

def to_reports(rows: list[dict]) -> tuple[list[Report], list[str], list[str]]:
    """Group dashboard rows into one Report per day, with region and national
    totals summed from the hospitals.

    Returns (reports, problems, warnings). A problem means the day can't be
    trusted and must not be stored. A warning is a quirk in the HSE's own
    figures (e.g. one hospital's count left blank): the day is stored exactly
    as the HSE published it - blanks stay blank, nothing is guessed.
    """
    problems: list[str] = []
    warnings: list[str] = []
    by_day: dict[str, list[dict]] = {}
    for r in rows:
        day = r.get("Date")
        if not isinstance(day, str) or not DATE_RE.match(day):
            problems.append(f"row without a valid date: {r}")
            continue
        by_day.setdefault(day, []).append(r)
    reports = []
    for day in sorted(by_day):
        day_problems = []
        hospitals, seen = [], set()
        for r in sorted(by_day[day], key=lambda x: (x["Hospital_Group_Name"] or "", x["Hospital"] or "")):
            name, region = (r["Hospital"] or "").strip(), (r["Hospital_Group_Name"] or "").strip()
            if not name or not region:
                day_problems.append(f"{day}: row without hospital or region: {r}")
                continue
            if name in seen:
                day_problems.append(f"{day}: {name} listed twice")
                continue
            seen.add(name)
            try:
                vals = {ours: _count(r.get(theirs)) for theirs, ours in SOURCE_COLUMNS.items()}
            except ValueError as e:
                day_problems.append(f"{day}: {name} has a value that isn't a whole number: {e}")
                continue
            total, ward = vals["total_trolleys"], vals["ward_trolleys"]
            if total is None:
                warnings.append(f"{day}: {name} has no trolley count (left blank)")
                vals["ed_trolleys"] = None
            elif ward is None:
                # The HSE PDF showed these as ward blank, ED = total (e.g. Naas,
                # 9 Nov 2026), so keep the blank and match the HSE's ED figure.
                warnings.append(f"{day}: {name} has no ward count (left blank; ED = total, as the HSE shows it)")
                vals["ed_trolleys"] = total
            else:
                vals["ed_trolleys"] = total - ward
            if any(v is not None and v < 0 for v in vals.values()):
                day_problems.append(f"{day}: {name} has a negative value {vals}")
            if (vals["over75_over_24h"] or 0) > (vals["waiting_over_24h"] or 0):
                warnings.append(f"{day}: {name} has more over-75s waiting 24h than people waiting 24h")
            hospitals.append(Row(name=name, kind="hospital", region=region, values=vals))
        counted = [h for h in hospitals if h.values["total_trolleys"] is not None]
        if len(counted) < MIN_HOSPITALS:
            day_problems.append(f"{day}: only {len(counted)} hospitals with figures "
                                f"(expected {MIN_HOSPITALS}+)")
        if day_problems:
            problems += day_problems
            continue
        rows_out = [Row(name="National Total", kind="national_total", region=None,
                        values=_sum(hospitals))]
        for region in sorted({h.region for h in hospitals}):
            rows_out.append(Row(name=region, kind="region_total", region=region,
                                values=_sum([h for h in hospitals if h.region == region])))
        reports.append(Report(snapshot_time=SNAPSHOT_TIME, report_date=day, rows=rows_out + hospitals))
    return reports, problems, warnings


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _count(v):
    """A whole-number count, or None if blank. Raises ValueError otherwise."""
    if v is None:
        return None
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str) and v.strip().lstrip("-").isdigit():
        return int(v.strip())
    raise ValueError(repr(v))


def _sum(rows: list[Row]) -> dict:
    out = {}
    for col in rows[0].values:
        vals = [r.values[col] for r in rows if r.values.get(col) is not None]
        out[col] = sum(vals) if vals else None
    return out
