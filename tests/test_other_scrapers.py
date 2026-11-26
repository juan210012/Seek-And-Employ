from datetime import date

from seek_and_employ.models import JobPosting, LiveStatus
from seek_and_employ.prefilter import exclusion_reason
from seek_and_employ.scrapers import make_scraper

FEED = b"""<?xml version="1.0" encoding="UTF-8" ?>
<rss version="2.0" xmlns:g="http://base.google.com/ns/1.0"><channel>
<item><title>Process Incident &amp; Problem Management (Toronto, ON, CA, M1L4S2)</title>
<description><![CDATA[&lt;p&gt;Run ITSM processes.&lt;/p&gt;&lt;img src=&quot;data:image/png;base64,AAAA&quot;&gt;]]></description>
<link>https://jobs.example.com/job/Toronto-Process/603602817/</link><guid>603602817</guid>
<g:expiration_date>2026-11-10</g:expiration_date><g:job_function>Computer Specialist</g:job_function>
<g:location>Toronto, ON, CA, M1L4S2</g:location></item>
<item><title>Analyst (Bogota, DC, CO)</title><description>x</description>
<link>https://jobs.example.com/job/Bogota/1/</link><guid>1</guid><g:location>Bogota, DC, CO</g:location></item>
</channel></rss>"""

LEVER = [{
    "id": "abc", "text": "Senior Incident, Problem & Change Specialist",
    "hostedUrl": "https://jobs.lever.co/eqbank/abc", "createdAt": 1785352214493,
    "categories": {"location": "Toronto", "allLocations": ["Toronto"], "commitment": "Full Time",
                   "department": "Infrastructure & Operations"},
    "description": "<p>Join us.</p>",
    "lists": [{"text": "What you'll do", "content": "<li>Run problem management</li>"}],
    "additional": "<p>Apply by October 30, 2026</p>",
    "workplaceType": "hybrid", "country": "CA",
}]


class Resp:
    def __init__(self, status=200, content=b"", payload=None, url="", text='<span itemprop="description">x</span>'):
        self.status_code, self.content, self._payload, self.url = status, content, payload, url
        self.text = text

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class Session:
    def __init__(self, routes):
        self.routes = routes

    def request(self, method, url, timeout=None, **kw):
        return self.routes(url)


def test_successfactors_feed_filters_country_and_maps_fields():
    s = make_scraper({"name": "Scotia", "type": "successfactors_rss",
                      "url": "https://jobs.example.com", "countries": ["CA"]}, request_delay=0)
    s.session = Session(lambda url: Resp(content=FEED))
    stubs = list(s.list_jobs())
    assert [x.external_id for x in stubs] == ["603602817"] and s.expected_total == 1
    p = s.fetch_detail(stubs[0])
    assert p.title == "Process Incident & Problem Management"
    assert p.location == "Toronto, ON, CA" and p.country == "CA"
    assert p.description_text == "Run ITSM processes."
    assert (p.closing_date, p.closing_date_source) == (date(2026, 11, 10), "field")
    assert p.department == "Computer Specialist"


def test_successfactors_errorpage_redirect_is_dead():
    s = make_scraper({"name": "Scotia", "type": "successfactors_rss",
                      "url": "https://jobs.example.com"}, request_delay=0)
    s.session = Session(lambda url: Resp(url="https://jobs.example.com/errorpage/?errortype=Exception"))
    assert s.is_live("https://jobs.example.com/job/x/9/", {}) is LiveStatus.DEAD
    s.session = Session(lambda url: Resp(url=url))
    assert s.is_live("https://jobs.example.com/job/x/9/", {}) is LiveStatus.LIVE


def test_lever_maps_fields_and_link_check():
    s = make_scraper({"name": "EQ Bank", "type": "lever",
                      "url": "https://jobs.lever.co/eqbank"}, request_delay=0)
    assert s.slug == "eqbank"
    s.session = Session(lambda url: Resp(payload=LEVER) if url.endswith("/eqbank")
                        else Resp(status=404 if url.endswith("/gone") else 200))
    stubs = list(s.list_jobs())
    p = s.fetch_detail(stubs[0])
    assert p.description_text.startswith("Workplace type: hybrid")
    assert "• Run problem management" in p.description_text
    assert p.closing_date == date(2026, 10, 30)
    assert p.location == "Toronto" and p.employment_type == "Full Time"
    assert s.is_live("https://jobs.lever.co/eqbank/gone", {}) is LiveStatus.DEAD
    assert s.is_live("https://jobs.lever.co/eqbank/abc", {}) is LiveStatus.LIVE


def test_country_exclusion():
    job = JobPosting("x", "PM", "u", location="Dublin, Ireland", country="Ireland",
                     description_text="remote")
    assert exclusion_reason(job, ["toronto"], ["Canada"]) == "country"
    job.country = "Canada"
    job.location = "Toronto, Ontario"
    assert exclusion_reason(job, ["toronto"], ["Canada"]) is None
    assert exclusion_reason(job, ["toronto"], None) is None


def avature_page(rows):
    trs = "".join(
        f'<tr><th><a data-map="job-detail-link" href="https://x.ca/en_CA/careers/JobDetail/{slug}/{i}" '
        f'title="{title}">{title}</a></th><td>{loc}</td><td>{mode}</td></tr>'
        for i, slug, title, loc, mode in rows)
    return f"<html><table>{trs}</table></html>"


AVATURE_DETAIL = """<html><main>
<article class="article article--details">Attendance Hybrid Posting date 09-Oct-2026</article>
<article class="article article--details">Skills Press space or enter keys to toggle section visibility Agile
Apply by October 24, 2026</article>
<article class="article article--actions">Apply</article></main></html>"""


def test_avature_paginates_excludes_and_maps_detail():
    pages = {
        0: avature_page([(1, "PM", "Project Manager", "Montreal, Quebec", "Hybrid"),
                         (2, "TELLER", "Teller", "Brampton, Ontario", "On-Site")]),
        20: avature_page([(3, "DL", "Delivery Lead", "Toronto, Ontario", "Hybrid")]),
        40: avature_page([(3, "DL", "Delivery Lead", "Toronto, Ontario", "Hybrid")]),  # repeat = end
    }

    def routes(url, params=None):
        if "SearchJobs" in url:
            return _html(pages.get(params["jobOffset"], "<html></html>"))
        return _html(AVATURE_DETAIL, url=url)

    s = make_scraper({"name": "NB", "type": "avature", "url": "https://x.ca/en_CA/careers",
                      "columns": ["location", "work_mode"],
                      "exclude": {"work_mode": ["On-Site"]}}, request_delay=0)
    s.session = type("S", (), {"request": lambda self, m, url, timeout=None, params=None, **kw: routes(url, params)})()
    stubs = list(s.list_jobs())
    assert [x.external_id for x in stubs] == ["1", "3"]
    assert stubs[0].location == "Montreal, Quebec"
    p = s.fetch_detail(stubs[0])
    assert p.description_text.startswith("Work arrangement: Hybrid")
    assert "toggle section" not in p.description_text and "Apply\n" not in p.description_text
    assert p.posted_date == date(2026, 10, 9) and p.closing_date == date(2026, 10, 24)


def test_avature_link_check():
    s = make_scraper({"name": "NB", "type": "avature", "url": "https://x.ca/en_CA/careers"},
                     request_delay=0)
    s.session = Session(lambda url: _html("", status=403, url="https://x.ca/en_CA/careers/Error"))
    assert s.is_live("https://x.ca/en_CA/careers/JobDetail/A/1", {}) is LiveStatus.DEAD
    s.session = Session(lambda url: _html("", status=403, url=url))  # bot block, not removal
    assert s.is_live("https://x.ca/en_CA/careers/JobDetail/A/1", {}) is LiveStatus.UNKNOWN


def _html(body, status=200, url=""):
    r = Resp(status=status, url=url)
    r.text = body
    return r


def test_successfactors_country_parsing():
    from seek_and_employ.scrapers.successfactors import _country
    assert _country(["Toronto", "ON", "CA", "M1L4S2"]) == "CA"
    assert _country(["Calgary", "AB", "CA"]) == "CA"
    assert _country(["San Jose", "CA", "US"]) == "US"
    assert _country(["Bogota", "DC", "CO"]) == "CO"


def test_successfactors_province_only_and_unify_country():
    from seek_and_employ.scrapers.successfactors import _country
    assert _country(["Mont-Royal", "QC"]) == "CA"
    assert _country(["Dorval", "QC", "CAN", "H4S 1Y9"]) == "CA"
    assert _country(["Wichita", "KS", "USA"]) == "US"
    assert _country(["Queretaro", "QUE", "MEX"]) == "MEX"
    assert _country(["Belfast", "Northern Ireland"]) == ""


def test_successfactors_unify_empty_job_page_is_dead():
    s = make_scraper({"name": "CN", "type": "successfactors_unify", "url": "https://x.ca"}, request_delay=0)
    s.session = Session(lambda url: Resp(url=url, text="<html>Job Details</html>"))
    assert s.is_live("https://x.ca/job/A/1-en_US/", {}) is LiveStatus.DEAD


def test_successfactors_country_with_trailing_empty_part():
    from seek_and_employ.scrapers.successfactors import _country
    assert _country(["München", "DEU", ""]) == "DEU"
