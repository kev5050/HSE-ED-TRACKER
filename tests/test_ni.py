"""Northern Ireland live waits (NI Direct). No network: reads a saved page."""
import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from edtracker import ni

FIXTURE = Path(__file__).parent / "fixtures" / "nidirect_2026-12-03.html"
HTML = FIXTURE.read_text()
NOW = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)


@pytest.fixture
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setattr(ni, "NI", tmp_path / "ni")
    monkeypatch.setattr(ni, "HISTORY", tmp_path / "ni" / "history")
    return tmp_path / "ni"


def by_id(reading):
    return {u.unit_id: u for u in reading.units}


def test_reads_both_tables():
    r = ni.parse_page(HTML)
    assert set(r.sections) == {"ed", "urgent"}
    assert r.sections["ed"] == "2026-12-03T09:44:00+00:00"
    assert len([u for u in r.units if u.section == "ed"]) == 10
    assert len([u for u in r.units if u.section == "urgent"]) == 5
    assert ni.validate(r, NOW) == []
    assert r.notes == []          # every unit has a known trust


def test_values_names_and_types():
    u = by_id(ni.parse_page(HTML))
    assert u["royal-victoria-hospital"].wait_mins == 362
    assert u["royal-victoria-hospital"].unit_type == "Emergency Department"
    assert u["royal-victoria-hospital"].trust == "Belfast"
    assert u["royal-childrens-hospital"].wait_mins == 21     # curly apostrophe on the page
    assert u["mid-ulster-hospital"].phone == "0300 123 1 123"
    assert u["mid-ulster-hospital"].name == "Mid Ulster Hospital"
    assert u["mid-ulster-hospital"].unit_type == "Minor Injuries Unit"
    assert u["lagan-valley-hospital"].name == "Lagan Valley Hospital"      # <p> blocks
    assert u["lagan-valley-hospital"].unit_type == "Urgent Care Centre"
    assert u["lagan-valley-hospital"].phone == "028 9260 4643"
    assert u["downe-hospital"].name == "Downe Hospital"                     # <a> + <span>
    assert u["downe-hospital"].unit_type == "Urgent Care Centre / Minor Injuries"
    assert u["south-tyrone-hospital"].wait_mins is None
    assert u["south-tyrone-hospital"].status == "Not Available"
    assert u["downe-hospital"].hours == "Open Mon-Fri 8.00 am-6.00 pm Open Sat-Sun 9.00 am–5.00 pm"


def test_name_and_type_run_together():
    page = HTML.replace("Mater Hospital<br>Emergency Department", "Mater HospitalEmergency Department")
    page = page.replace("<tr><td>South Tyrone Hospital (PHONE FIRST 0300 123 3 111)<br>Minor Injuries Unit</td>",
                        "<tr><td>South Tyrone HospitalMinor Injury Unit</td>")
    u = by_id(ni.parse_page(page))
    assert u["mater-hospital"].unit_type == "Emergency Department"
    assert u["south-tyrone-hospital"].unit_type == "Minor Injury Unit"
    assert ni.parse_page(page).notes == []


def test_summer_time_and_pm():
    t = ni.parse_last_updated("Last updated: 2.05 pm, Monday 6 July 2026.")
    assert t.isoformat() == "2026-07-06T14:05:00+01:00"
    assert ni.parse_last_updated("Last updated: 12.10 am, Friday 4 December 2026").hour == 0
    assert ni.parse_last_updated("Last updated: 12.10 pm, Friday 4 December 2026").hour == 12


def test_wait_formats():
    assert ni.parse_wait("230 mins") == 230
    assert ni.parse_wait("1 min") == 1
    assert ni.parse_wait("3 hrs 5 mins") == 185
    assert ni.parse_wait("Not Available") is None
    assert ni.parse_wait("Closed") is None


def test_unreadable_wait_fails_rather_than_guessing():
    bad = HTML.replace("230 mins", "230ish")
    with pytest.raises(ValueError):
        ni.parse_page(bad)


def test_missing_eds_fail_the_check():
    rows = HTML.split("<h2>Emergency Departments</h2>")
    cut = rows[1].split("</tbody>")[0].split("</tr>")[:5]
    page = rows[0] + "<h2>Emergency Departments</h2>" + "</tr>".join(cut) + "</tr></tbody></table>"
    r = ni.parse_page(page)
    assert any("emergency departments" in p for p in ni.validate(r, NOW))


def test_new_unit_is_kept_with_a_note():
    page = HTML.replace("South West Acute Hospital", "New Town Hospital")
    r = ni.parse_page(page)
    assert by_id(r)["new-town-hospital"].trust is None
    assert r.notes[0].startswith("new unit on the page, trust unknown: New Town Hospital")


def test_page_layout_change_is_an_error(tmp_data):
    assert ni.run(html="<html><p>Service unavailable</p></html>", now=NOW) == 1
    state = json.loads((tmp_data / "state.json").read_text())
    assert "no emergency department table" in state["errors"][-1]["error"]
    assert not (tmp_data / "latest.json").exists()


def test_run_stores_once_per_update(tmp_data):
    assert ni.run(html=HTML, now=NOW) == 0
    assert ni.run(html=HTML, now=NOW) == 0          # same "Last updated": no new rows
    rows = list(csv.DictReader((tmp_data / "history" / "2026.csv").open()))
    assert len(rows) == 15
    latest = json.loads((tmp_data / "latest.json").read_text())
    assert latest["sections"]["ed"] == "2026-12-03T09:44:00+00:00"
    newer = HTML.replace("9.44 am", "10.44 am")
    assert ni.run(html=newer, now=NOW.replace(hour=11)) == 0
    assert len(list(csv.DictReader((tmp_data / "history" / "2026.csv").open()))) == 30


def test_stale_page_is_stored_but_fails(tmp_data):
    assert ni.run(html=HTML, now=NOW.replace(hour=15)) == 1
    assert (tmp_data / "latest.json").exists()


def test_overnight_allows_longer(tmp_data):
    # Figures from 9.44pm: at 2am (4h later) that's fine overnight...
    late = HTML.replace("9.44 am", "9.44 pm")
    assert ni.run(html=late, now=datetime(2026, 12, 4, 2, 0, tzinfo=timezone.utc)) == 0
    # ...but by 8am (10h later) it fails.
    assert ni.run(html=late, now=datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc)) == 1
    # Daytime keeps the 3-hour limit.
    assert ni.run(html=HTML, now=datetime(2026, 12, 3, 13, 0, tzinfo=timezone.utc)) == 1

