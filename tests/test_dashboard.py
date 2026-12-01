import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from edtracker import __main__ as cli
from edtracker import dashboard, store
from edtracker.parse import Report, Row

# A real dashboard response for 25 and 26 Nov 2026 (saved 1 Dec 2026).
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "dashboard_2026-11-25_26.json"


@pytest.fixture(scope="module")
def rows():
    return dashboard.decode(json.loads(FIXTURE.read_text()))


@pytest.fixture
def tmp_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(store, "HISTORY", tmp_path / "history")
    return tmp_path


def test_decode_real_response(rows):
    assert len(rows) == 58
    assert {r["Date"] for r in rows} == {"2026-11-25", "2026-11-26"}
    beaumont = next(r for r in rows if r["Date"] == "2026-11-26" and r["Hospital"] == "Beaumont Hospital")
    assert beaumont["Hospital_Group_Name"] == "HSE Dublin & North East"
    assert all(isinstance(r["TimeTotal_8am"], int) for r in rows)


def test_matches_the_last_hse_pdf(rows):
    """26 Nov was the last day with a PDF. Its national figures (from
    data/history, parsed from that PDF) must match the dashboard's."""
    reports, problems, warnings = dashboard.to_reports(rows)
    assert problems == [] and warnings == []
    nat = next(r for r in reports if r.report_date == "2026-11-26").national().values
    assert nat["total_trolleys"] == 390
    assert nat["waiting_over_24h"] == 91
    assert nat["over75_over_24h"] == 5


def test_regions_add_up(rows):
    reports, _, _ = dashboard.to_reports(rows)
    for rep in reports:
        assert len(rep.hospitals()) == 29
        for col in ("total_trolleys", "ward_trolleys", "ed_trolleys", "delayed_transfers"):
            assert sum(r.values[col] for r in rep.regions()) == rep.national().values[col]
            assert sum(h.values[col] for h in rep.hospitals()) == rep.national().values[col]
        for h in rep.hospitals():
            v = h.values
            assert v["ed_trolleys"] + v["ward_trolleys"] == v["total_trolleys"]
        assert rep.snapshot_id.endswith("T08:00")


def _result(schema, dm0, dicts=None):
    return {"result": {"data": {
        "descriptor": {"Select": [{"Name": f"fact_sbar.{n}"} for n, _ in schema]},
        "dsr": {"DS": [{"PH": [{"DM0": dm0}], "ValueDicts": dicts or {}}]}}}}


def test_decode_repeats_nulls_and_dictionaries():
    schema = [("Date", 7), ("Hospital", 1), ("TimeTotal_8am", 4)]
    s = [{"N": f"G{i}", "T": t, **({"DN": "D0"} if n == "Hospital" else {})}
         for i, (n, t) in enumerate(schema)]
    res = _result(schema, [
        {"S": s, "C": [1795651200000, 0, 7]},       # 2026-11-26, dict[0], 7
        {"C": [1, 3], "R": 1},                      # date repeated
        {"C": [1], "R": 1, "Ø": 4},                 # date repeated, trolleys null
    ], {"D0": ["A Hospital", "B Hospital"]})
    assert dashboard.decode(res) == [
        {"Date": "2026-11-26", "Hospital": "A Hospital", "TimeTotal_8am": 7},
        {"Date": "2026-11-26", "Hospital": "B Hospital", "TimeTotal_8am": 3},
        {"Date": "2026-11-26", "Hospital": "B Hospital", "TimeTotal_8am": None},
    ]


def test_decode_refuses_partial_results():
    res = _result([("Date", 7)], [])
    res["result"]["data"]["dsr"]["DS"][0]["RT"] = [["x"]]
    with pytest.raises(dashboard.DashboardError):
        dashboard.decode(res)


def _hospital(day, name, region="HSE Mid West", total=5, ward=1, **extra):
    return {"Date": day, "Hospital": name, "Hospital_Group_Name": region,
            "TimeTotal_8am": total, "Ward_Trolleys_In_Use_8am": ward,
            "AdditionalCapacityOpen_Morning": 2, "DTOC_Total": 3,
            "over24hrs8am": 1, "Over75Greater24hr8am": 0, **extra}


def _day(day, n=29, **extra):
    return [_hospital(day, f"Hospital {i}", **extra) for i in range(n)]


def test_bad_days_are_flagged():
    for rows, msg in [
        (_day("2026-11-27", n=10), "only 10 hospitals"),
        (_day("2026-11-27") + [_hospital("2026-11-27", "Hospital 1")], "listed twice"),
        (_day("2026-11-27", total=1, ward=4), "negative"),
    ]:
        reports, problems, _ = dashboard.to_reports(rows)
        assert reports == [] and any(msg in p for p in problems)


def test_hse_quirks_are_kept_as_published_not_guessed():
    rows = _day("2026-10-14") + [_hospital("2026-10-14", "Naas General Hospital", total=None, ward=None)]
    rows[0]["Over75Greater24hr8am"] = 5
    reports, problems, warnings = dashboard.to_reports(rows)
    assert problems == [] and len(reports) == 1
    assert any("Naas" in w and "no trolley count" in w for w in warnings)
    assert any("over-75s" in w for w in warnings)
    naas = next(h for h in reports[0].hospitals() if h.name == "Naas General Hospital")
    assert naas.values["total_trolleys"] is None and naas.values["ed_trolleys"] is None
    assert reports[0].national().values["total_trolleys"] == 29 * 5   # blank isn't counted as 0
    assert reports[0].hospitals()[0].values["over75_over_24h"] == 5    # stored as the HSE published it


def test_build_query_limits_dates():
    template = {"version": "1.0.0", "modelId": 1, "queries": [
        {"Query": {"Commands": []}, "ApplicationContext": {"DatasetId": "x", "Sources": []}}]}
    body = dashboard.build_query(template, date(2026, 11, 1), date(2026, 11, 7))
    q = body["queries"][0]["Query"]["Commands"][0]["SemanticQueryDataShapeCommand"]["Query"]
    values = [w["Condition"]["Comparison"]["Right"]["Literal"]["Value"] for w in q["Where"]]
    assert values == ["datetime'2026-11-01T00:00:00'", "datetime'2026-11-07T00:00:00'"]
    assert [s["Name"] for s in q["Select"]] == [f"fact_sbar.{c}" for c in dashboard.SELECT]
    assert body["modelId"] == 1 and "Sources" not in body["queries"][0]["ApplicationContext"]


def test_dashboard_replaces_a_14_00_pdf_day(tmp_store):
    pdf_day = Report("14:00", "2026-11-21", [Row("UH Limerick", "hospital", "HSE Mid West",
                                                {"total_trolleys": 1, "ward_trolleys": 0})])
    store.upsert_report(pdf_day)
    reports, _, _ = dashboard.to_reports(_day("2026-11-21"))
    store.upsert_report(reports[0], replace_day=True)
    ids = {r["snapshot_id"] for r in store.read_history()}
    assert ids == {"2026-11-21T08:00"}


class FakeNow(datetime):
    hour_utc = 15

    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 1, cls.hour_utc, 0, tzinfo=timezone.utc)


def _run(monkeypatch, rows, hour=15):
    monkeypatch.setattr(dashboard, "fetch_rows", lambda start, end: rows)
    FakeNow.hour_utc = hour
    monkeypatch.setattr(cli, "datetime", FakeNow)
    return cli.run_dashboard(date(2026, 11, 29), date(2026, 12, 1), check_stale=True)


def test_update_stores_days_and_passes(tmp_store, monkeypatch):
    rows = _day("2026-11-29") + _day("2026-11-30") + _day("2026-12-01")
    assert _run(monkeypatch, rows) == 0
    latest = json.loads((tmp_store / "latest.json").read_text())
    assert latest["snapshot_id"] == "2026-12-01T08:00"
    assert latest["national"]["total_trolleys"] == 29 * 5
    state = store.load_state()
    assert state["dashboard"]["latest_date"] == "2026-12-01"
    assert state["dashboard"]["missing_days"] == []


def test_update_fails_when_today_is_missing_in_the_afternoon(tmp_store, monkeypatch):
    rows = _day("2026-11-29") + _day("2026-11-30")
    assert _run(monkeypatch, rows, hour=15) == 1
    assert store.load_state()["dashboard"]["missing_days"] == ["2026-12-01"]


def test_update_waits_for_today_in_the_morning(tmp_store, monkeypatch):
    rows = _day("2026-11-29") + _day("2026-11-30")
    assert _run(monkeypatch, rows, hour=9) == 0


def test_update_fails_on_a_gap_and_never_stores_a_bad_day(tmp_store, monkeypatch):
    rows = _day("2026-11-29") + _day("2026-11-30", n=10) + _day("2026-12-01")
    assert _run(monkeypatch, rows) == 1
    days = {r["report_date"] for r in store.read_history()}
    assert days == {"2026-11-29", "2026-12-01"}
    info = store.load_state()["dashboard"]
    assert info["missing_days"] == [] and info["failed_days"] == ["2026-11-30"]


def test_update_records_a_dashboard_failure(tmp_store, monkeypatch):
    def boom(start, end):
        raise dashboard.DashboardError("dashboard never asked for data")
    monkeypatch.setattr(dashboard, "fetch_rows", boom)
    assert cli.run_dashboard(date(2026, 11, 29), date(2026, 12, 1), check_stale=True) == 1
    assert store.load_state()["errors"][-1]["source"] == "dashboard"


def test_a_half_filled_today_is_held_back_not_stored(tmp_store, monkeypatch):
    rows = _day("2026-11-29") + _day("2026-11-30") + _day("2026-12-01", n=12)
    assert _run(monkeypatch, rows, hour=9) == 0          # morning: not an error yet
    assert {r["report_date"] for r in store.read_history()} == {"2026-11-29", "2026-11-30"}
    rows = _day("2026-11-29") + _day("2026-11-30") + _day("2026-12-01", n=27)
    assert _run(monkeypatch, rows, hour=15) == 1         # afternoon: still incomplete -> STALE
    assert "2026-12-01" not in {r["report_date"] for r in store.read_history()}
    assert store.load_state()["dashboard"]["missing_days"] == []


def test_a_bad_reread_of_a_stored_day_is_not_called_missing(tmp_store, monkeypatch):
    good = _day("2026-11-29") + _day("2026-11-30") + _day("2026-12-01")
    assert _run(monkeypatch, good) == 0
    bad = _day("2026-11-29") + _day("2026-11-30") + [_hospital("2026-11-30", "Hospital 1")] + _day("2026-12-01")
    assert _run(monkeypatch, bad) == 1
    info = store.load_state()["dashboard"]
    assert info["missing_days"] == [] and info["failed_days"] == ["2026-11-30"]
    assert "2026-11-30" in {r["report_date"] for r in store.read_history()}   # good copy kept


def test_odd_rows_fail_the_day_without_crashing(tmp_store, monkeypatch):
    rows = _day("2026-11-29") + _day("2026-11-30") + _day("2026-12-01")
    rows.append({**_hospital("2026-11-30", "X"), "Date": None})
    rows[0]["TimeTotal_8am"] = "12"            # a number sent as text is still read
    rows[30]["DTOC_Total"] = "n/a"             # 2026-11-30: not a number -> day not stored
    assert _run(monkeypatch, rows) == 1
    days = {r["report_date"] for r in store.read_history()}
    assert days == {"2026-11-29", "2026-12-01"}
    assert store.load_state()["dashboard"]["failed_days"] == ["2026-11-30"]


def test_blank_ward_count_stays_blank_and_ed_matches_the_hse():
    """Naas, 9 Nov 2026: the HSE PDF showed ward blank and ED 29 = total."""
    rows = _day("2026-11-27") + [_hospital("2026-11-27", "Naas General Hospital", total=9, ward=None)]
    reports, problems, warnings = dashboard.to_reports(rows)
    naas = next(h for h in reports[0].hospitals() if h.name == "Naas General Hospital")
    assert naas.values["ward_trolleys"] is None            # not turned into a 0
    assert naas.values["ed_trolleys"] == naas.values["total_trolleys"] == 9
    assert any("no ward count" in w for w in warnings)


def test_long_ranges_are_split_into_chunks():
    chunks = dashboard.date_chunks(date(2023, 1, 1), date(2026, 12, 1))
    assert chunks[0] == (date(2023, 1, 1), date(2023, 12, 31))
    assert chunks[-1][1] == date(2026, 12, 1)
    assert all((b - a).days + 1 <= dashboard.CHUNK_DAYS for a, b in chunks)
    assert all(chunks[i][1].toordinal() + 1 == chunks[i + 1][0].toordinal() for i in range(len(chunks) - 1))
    assert dashboard.CHUNK_DAYS * 29 < 30000
