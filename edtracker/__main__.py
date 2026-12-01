"""Command line.

  python -m edtracker update                 read the last 7 days from the HSE dashboard
  python -m edtracker backfill 2026-10-01    read every day from a date (end optional)
  python -m edtracker parse file.pdf         parse one old-style PDF and print it (debugging)
  python -m edtracker ingest file.pdf ...    add old-style PDFs you downloaded by hand
  python -m edtracker rebuild                regenerate latest.json / hospitals.json
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import dashboard, fetch, store
from .parse import parse_pdf, validate

RAW = store.DATA / "raw"


def process_bytes(pdf: bytes, source: str, state: dict) -> str:
    """Parse, validate and store one PDF. Returns 'new', 'unchanged' or 'error'."""
    digest = fetch.sha256(pdf)
    seen = state["processed"].get(source)
    if seen and seen["sha256"] == digest:
        return "unchanged"
    with tempfile.NamedTemporaryFile(suffix=".pdf") as tmp:
        tmp.write(pdf)
        tmp.flush()
        try:
            report = parse_pdf(tmp.name)
        except Exception as e:  # noqa: BLE001 - want any parse failure recorded
            return _error(state, source, f"parse failed: {e}", pdf)
    problems = validate(report)
    if problems:
        return _error(state, source, "totals don't reconcile: " + "; ".join(problems[:5]), pdf)

    RAW.mkdir(parents=True, exist_ok=True)
    (RAW / f"{report.snapshot_id.replace(':', '')}.pdf").write_bytes(pdf)
    store.upsert_report(report)
    state["processed"][source] = {
        "sha256": digest,
        "snapshot_id": report.snapshot_id,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    print(f"  stored {report.snapshot_id} ({len(report.hospitals())} hospitals) from {source}")
    return "new"


def _error(state, source, msg, pdf):
    print(f"  ERROR {source}: {msg}")
    fail_dir = store.DATA / "failed"
    fail_dir.mkdir(parents=True, exist_ok=True)
    (fail_dir / (Path(source).name or "unknown.pdf")).write_bytes(pdf)
    state["errors"] = (state.get("errors", []) + [{
        "source": source, "error": msg,
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}])[-50:]
    return "error"


UPDATE_DAYS = 7          # re-read the last week each run, to pick up HSE corrections
CHECK_TODAY_FROM_UTC = 14  # after this hour, today's 8am figures should be on the dashboard


def run_dashboard(start: date, end: date, check_stale: bool = False) -> int:
    """Read days start..end from the HSE dashboard, validate, and store them."""
    state = store.load_state()
    info = state.setdefault("dashboard", {})
    now = datetime.now(timezone.utc)
    try:
        rows = dashboard.fetch_rows(start, end)
    except Exception as e:  # noqa: BLE001 - any failure must be recorded and reported
        print(f"ERROR reading the HSE dashboard: {e}")
        state["errors"] = (state.get("errors", []) + [{
            "source": "dashboard", "error": str(e)[:500],
            "at": now.isoformat(timespec="seconds")}])[-50:]
        store.save_state(state)
        return 1
    reports, problems, warnings = dashboard.to_reports(rows)
    bad_days = {p[:10] for p in problems}
    for p in problems:
        print(f"  PROBLEM {p}")
    for w in warnings:
        print(f"  HSE data note: {w}")
    info["data_notes"] = sorted(set(info.get("data_notes", [])) | set(warnings))[-100:]
    stored = 0
    for report in reports:
        if report.report_date in bad_days:
            continue        # never store a day that failed a check
        store.upsert_report(report, replace_day=True)
        stored += 1
    got = {r.report_date for r in reports} - bad_days
    wanted = {(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)}
    missing = sorted(wanted - got)
    known_missing = set(info.get("missing_days", []))
    info["missing_days"] = sorted((known_missing | set(missing)) - got)
    if got:
        info["latest_date"] = max(got | ({info["latest_date"]} if info.get("latest_date") else set()))
    info["last_run"] = now.isoformat(timespec="seconds")
    save_and_rebuild(state)
    print(f"done: {len(rows)} rows, {stored} days stored, {len(problems)} problems"
          + (f", no data for: {', '.join(missing)}" if missing else ""))

    failed = bool(problems)
    if check_stale:
        latest = date.fromisoformat(info["latest_date"]) if info.get("latest_date") else None
        expected = end if now.hour >= CHECK_TODAY_FROM_UTC else end - timedelta(days=1)
        if latest is None or latest < expected:
            print(f"STALE: the HSE dashboard has no figures for {expected} yet "
                  f"(newest: {latest}). See README > 'If it breaks'.")
            failed = True
    return 1 if failed else 0


def save_and_rebuild(state):
    store.save_state(state)
    store.rebuild_outputs()


def main(argv=None):
    p = argparse.ArgumentParser(prog="edtracker")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("update")
    b = sub.add_parser("backfill")
    b.add_argument("start", type=date.fromisoformat)
    b.add_argument("end", type=date.fromisoformat, nargs="?", default=None)
    pp = sub.add_parser("parse")
    pp.add_argument("pdf")
    ing = sub.add_parser("ingest")
    ing.add_argument("pdfs", nargs="+")
    sub.add_parser("rebuild")
    a = p.parse_args(argv)

    if a.cmd == "update":
        today = datetime.now(timezone.utc).date()
        return run_dashboard(today - timedelta(days=UPDATE_DAYS - 1), today, check_stale=True)
    if a.cmd == "backfill":
        end = a.end or datetime.now(timezone.utc).date()
        print(f"backfilling {(end - a.start).days + 1} days from the HSE dashboard")
        return run_dashboard(a.start, end)
    if a.cmd == "parse":
        r = parse_pdf(a.pdf)
        print(json.dumps({"snapshot_id": r.snapshot_id, "problems": validate(r),
                          "rows": [x.to_dict() for x in r.rows]}, indent=2))
        return 0
    if a.cmd == "ingest":
        state = store.load_state()
        res = [process_bytes(Path(f).read_bytes(), f"file:{Path(f).name}", state) for f in a.pdfs]
        save_and_rebuild(state)
        return 1 if "error" in res else 0
    if a.cmd == "rebuild":
        store.rebuild_outputs()
        return 0


if __name__ == "__main__":
    sys.exit(main())
