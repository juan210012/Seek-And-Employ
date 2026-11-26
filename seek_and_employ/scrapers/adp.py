"""ADP Workforce Now career centers (workforcenow.adp.com/.../recruitment.html).

Jobs come from ADP's public staffing API: one list call per career center, then
one call per job for its description. A removed job's detail comes back as an
empty record (HTTP 200, no title). The public job link uses the ExternalJobID
custom field, not the API's item id.

Config:
  cid:     the employer's ADP client id (the `cid=` in its careers link)
  cc_ids:  career center ids (the `ccId=` values); jobs are de-duplicated across them
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

import requests

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

API = "https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/job-requisitions"
PUBLIC = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html"
PAGE_SIZE = 100


@register("adp_wfn")
class ADPScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.cid = config["cid"]
        self.cc_ids = config.get("cc_ids") or [None]
        self.company = config.get("company", self.name)

    def _params(self, cc_id: str | None, **extra) -> dict:
        params = {"cid": self.cid, "lang": "en_CA", "locale": "en_CA", **extra}
        if cc_id:
            params["ccId"] = cc_id
        return params

    def list_jobs(self) -> Iterator[JobStub]:
        seen: set[str] = set()
        for cc_id in self.cc_ids:
            skip = 0
            while True:
                resp = self.request("GET", API, params=self._params(
                    cc_id, iccFlag="yes", eccFlag="yes", **{"$top": PAGE_SIZE, "$skip": skip}))
                resp.raise_for_status()
                data = resp.json()
                jobs = data.get("jobRequisitions") or []
                total = (data.get("meta") or {}).get("totalNumber", 0)
                for job in jobs:
                    item_id = job["itemID"]
                    if item_id in seen:
                        continue
                    seen.add(item_id)
                    yield JobStub(item_id, job.get("requisitionTitle", "").strip(), PUBLIC,
                                  _locations(job), meta={"cc_id": cc_id, "item_id": item_id})
                skip += len(jobs)
                if not jobs or skip >= total:
                    break
        self.expected_total = len(seen)

    def _detail(self, item_id: str, cc_id: str | None) -> dict:
        resp = self.request("GET", f"{API}/{item_id}", params=self._params(cc_id))
        resp.raise_for_status()
        return resp.json()

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        job = self._detail(stub.external_id, stub.meta.get("cc_id"))
        if not job.get("requisitionTitle"):
            raise RuntimeError("job has no details (removed)")
        text = html_to_text(job.get("requisitionDescription") or "")
        level = (job.get("workLevelCode") or {}).get("shortName")
        if level:
            text = f"Employment: {level}\n\n{text}"
        external = _custom_string(job, "ExternalJobID")
        url = f"{PUBLIC}?cid={self.cid}&lang=en_CA" + \
            (f"&ccId={stub.meta['cc_id']}" if stub.meta.get("cc_id") else "") + \
            (f"&jobId={external}" if external else "")
        posted = None
        if job.get("postDate"):
            try:
                posted = date.fromisoformat(job["postDate"][:10])
            except ValueError:
                pass
        closing = parse_deadline(text)
        return JobPosting(
            external_id=stub.external_id,
            title=job["requisitionTitle"].strip(),
            url=url,
            company=self.company,
            location=_locations(job) or stub.location,
            department=_custom_string(job, "JobClass"),
            employment_type=level,
            posted_date=posted,
            closing_date=closing,
            closing_date_source="regex" if closing else None,
            salary_text=parse_salary(text),
            country="CA",
            description_text=text,
            meta=stub.meta,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        item_id = meta.get("item_id")
        if not item_id:
            return LiveStatus.UNKNOWN
        try:
            job = self._detail(item_id, meta.get("cc_id"))
        except (requests.RequestException, ValueError):
            return LiveStatus.UNKNOWN
        return LiveStatus.LIVE if job.get("requisitionTitle") else LiveStatus.DEAD


def _locations(job: dict) -> str | None:
    names = []
    for loc in job.get("requisitionLocations") or []:
        name = ((loc.get("nameCode") or {}).get("shortName") or "").strip()
        if name and name not in names:
            names.append(name)
    return "; ".join(names) or None


def _custom_string(job: dict, code: str) -> str | None:
    for field in (job.get("customFieldGroup") or {}).get("stringFields") or []:
        if (field.get("nameCode") or {}).get("codeValue") == code and field.get("stringValue"):
            return field["stringValue"]
    return None
