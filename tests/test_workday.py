from datetime import date

from seek_and_employ.models import JobStub, LiveStatus
from seek_and_employ.scrapers import make_scraper

CANADA = {"descriptor": "Canada", "id": "ca-id", "count": 3}
FACETS = [
    {"facetParameter": "Country", "descriptor": "Country",
     "values": [CANADA, {"descriptor": "United States of America", "id": "us-id", "count": 9}]},
    {"facetParameter": "locationMainGroup", "values": [
        {"facetParameter": "Location", "descriptor": "Locations",
         "values": [{"descriptor": "Toronto", "id": "tor-id", "count": 2}]},
    ]},
]

POSTINGS = [
    {"title": f"Job {i}", "externalPath": f"/job/Toronto-ON-CAN/Job-{i}_R{i}",
     "locationsText": "Toronto, ON, CAN"} for i in range(25)
]

DETAIL = {"jobPostingInfo": {
    "title": "Manager, Mutual Fund Governance",
    "jobDescription": "<p>Application Deadline: 10/19/2026</p><p>Job Family Group: "
                      "Strategy &amp; Change</p><p>Salary: $70,000.00 - $150,000.00</p>",
    "location": "Toronto, ON, CAN", "additionalLocations": ["MONTREAL, QC, CAN"],
    "startDate": "2026-10-09", "endDate": "2026-10-20", "timeType": "Full time",
    "jobReqId": "R260025592", "posted": True,
}}


class FakeResponse:
    def __init__(self, status, payload=None):
        self.status_code, self._payload, self.url = status, payload, ""

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeSession:
    def __init__(self, details=None):
        self.calls = []
        self.details = details or {}

    def request(self, method, url, timeout=None, json=None, **kw):
        self.calls.append((method, url, json))
        if method == "POST":
            # A real Workday quirk: total is only reliable on the first page.
            off, lim = json["offset"], json["limit"]
            return FakeResponse(200, {"total": len(POSTINGS) if off == 0 else 0,
                                      "facets": FACETS,
                                      "jobPostings": POSTINGS[off:off + lim]})
        path = url.split("/External", 1)[1]
        if path in self.details:
            return FakeResponse(*self.details[path])
        return FakeResponse(404, {"httpStatus": 404})


def scraper(session, facets=None):
    s = make_scraper({"name": "BMO", "type": "workday",
                      "url": "https://bmo.wd3.myworkdayjobs.com/en-US/External",
                      "facets": facets or {}}, request_delay=0)
    s.session = session
    return s


def test_url_parsing():
    s = scraper(FakeSession())
    assert s.api_base == "https://bmo.wd3.myworkdayjobs.com/wday/cxs/bmo/External"
    assert s.public_base == "https://bmo.wd3.myworkdayjobs.com/en-US/External"


def test_list_jobs_paginates_and_resolves_facets():
    session = FakeSession()
    s = scraper(session, facets={"Country": ["Canada"], "Locations": ["Toronto"]})
    stubs = list(s.list_jobs())
    assert len(stubs) == 25 and s.expected_total == 25
    assert stubs[0].external_id == "Job-0_R0"
    assert stubs[0].url == "https://bmo.wd3.myworkdayjobs.com/en-US/External/job/Toronto-ON-CAN/Job-0_R0"
    searches = [c[2] for c in session.calls if c[0] == "POST" and c[2]["appliedFacets"]]
    assert searches[0]["appliedFacets"] == {"Country": ["ca-id"], "Location": ["tor-id"]}
    assert [c["offset"] for c in searches] == [0, 20]


def test_fetch_detail_maps_fields():
    path = "/job/Toronto-ON-CAN/Manager_R1"
    s = scraper(FakeSession({path: (200, DETAIL)}))
    stub = JobStub("Manager_R1", "x", "u", "2 Locations", {"api_path": path})
    p = s.fetch_detail(stub)
    assert p.location == "Toronto, ON, CAN; MONTREAL, QC, CAN"
    assert p.closing_date == date(2026, 10, 19) and p.closing_date_source == "regex"
    assert p.posted_date == date(2026, 10, 9)
    assert p.department == "Strategy & Change"
    assert p.salary_text == "$70,000.00 - $150,000.00"
    assert p.meta["req_id"] == "R260025592"


def test_fetch_detail_falls_back_to_end_date():
    path = "/job/x/NoDeadline_R2"
    info = dict(DETAIL["jobPostingInfo"], jobDescription="<p>No deadline here</p>")
    s = scraper(FakeSession({path: (200, {"jobPostingInfo": info})}))
    stub = JobStub("NoDeadline_R2", "x", "u", None, {"api_path": path})
    p = s.fetch_detail(stub)
    assert p.closing_date == date(2026, 10, 20) and p.closing_date_source == "field"


def test_is_live():
    s = scraper(FakeSession({
        "/job/live": (200, DETAIL),
        "/job/unposted": (200, {"jobPostingInfo": {"posted": False}}),
        "/job/flaky": (503, None),
        "/job/taken-down": (403, {"errorCode": "S22", "httpStatus": 403, "message": "permission denied"}),
        "/job/blocked": (403, None),
    }))
    assert s.is_live("u", {"api_path": "/job/live"}) is LiveStatus.LIVE
    assert s.is_live("u", {"api_path": "/job/gone"}) is LiveStatus.DEAD
    assert s.is_live("u", {"api_path": "/job/unposted"}) is LiveStatus.DEAD
    assert s.is_live("u", {"api_path": "/job/flaky"}) is LiveStatus.UNKNOWN
    assert s.is_live("u", {"api_path": "/job/taken-down"}) is LiveStatus.DEAD
    assert s.is_live("u", {"api_path": "/job/blocked"}) is LiveStatus.UNKNOWN
