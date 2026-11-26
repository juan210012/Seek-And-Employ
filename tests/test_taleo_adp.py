from seek_and_employ.scrapers.adp import _custom_string, _locations
from seek_and_employ.scrapers.taleo import _history_parts, _readable


def test_taleo_location_and_history_parsing():
    assert _readable("Nunavut-Baker Lake") == "Baker Lake, Nunavut"
    assert _readable("Quebec-Val-d'Or") == "Val-d'Or, Quebec"
    assert _readable("Multiple Locations") == "Multiple Locations"
    page = '<input name="initialHistory" value="ftlx0!|!requisitionDescriptionInterface!|!desc">'
    assert _history_parts(page) == ["ftlx0", "requisitionDescriptionInterface", "desc"]
    assert _history_parts('<input name="initialHistory" value="ftlx0!|!other">') is None


def test_adp_fields():
    job = {"requisitionLocations": [{"nameCode": {"shortName": " Ottawa, ON, CA"}},
                                    {"nameCode": {"shortName": "Ottawa, ON, CA"}}],
           "customFieldGroup": {"stringFields": [
               {"nameCode": {"codeValue": "ExternalJobID"}, "stringValue": "567366"}]}}
    assert _locations(job) == "Ottawa, ON, CA"
    assert _custom_string(job, "ExternalJobID") == "567366"
    assert _custom_string(job, "JobClass") is None


def test_ukg_locations():
    from seek_and_employ.scrapers.ukg import _country, _locations
    locs = [{"Address": {"City": "Guelph", "State": {"Code": "ON"}, "Country": {"Code": "CAN"}}},
            {"Address": {"City": "Toronto", "State": {"Code": "ON"}, "Country": {"Code": "CAN"}}}]
    assert _locations(locs) == "Guelph, ON; Toronto, ON"
    assert _country(locs) == "CA"


def test_taleo_ftl_rows():
    from seek_and_employ.scrapers.taleo import _ftl_rows
    parts = ["x", "161853", "Staff Officer", "161853", "Staff Officer", "161853", "161853", "161853",
             "161853", "161853", "261637", "France-Paris", "false", "", "", "", "",
             "06-Dec-2026, 11\\:59\\:00 PM", "CSO", "NATO Grade G12", "Apply"]
    rows = list(_ftl_rows(parts, "https://x.taleo.net/careersection/2"))
    assert len(rows) == 1
    r = rows[0]
    assert (r.external_id, r.title, r.location) == ("161853", "Staff Officer", "Paris, France")
    assert r.url.endswith("jobdetail.ftl?job=261637&lang=en")
    assert (r.meta["org"], r.meta["grade"]) == ("CSO", "NATO Grade G12")


def test_gcjobs_location_readable():
    from seek_and_employ.scrapers.gcjobs import DEADLINE, _readable
    assert _readable("Borden (Ontario)") == "Borden, Ontario"
    assert _readable("Gatineau (Québec); Ottawa (Ontario)") == "Gatineau, Québec; Ottawa, Ontario"
    assert DEADLINE.search("Deadline: October 12, 2001 - 18:00").group(1) == "October 12, 2001"
    assert DEADLINE.search("Closing date: October 22, 2026 - 23:59").group(1) == "October 22, 2026"
