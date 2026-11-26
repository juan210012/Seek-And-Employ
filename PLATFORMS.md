# Employers not yet scraped

Identified 2026-10-11 while expanding beyond banks. Employers on supported
platforms (Workday, Avature, SuccessFactors, Lever) are already in
`sources.yaml`. This file lists the rest by platform, most reusable first.

| Platform | Employers | Effort |
|---|---|---|
| Oracle HCM (Candidate Experience) | Canadian Natural Resources, Nokia, Metrolinx | New scraper using Oracle's public job-requisitions REST API. Covers 3. |
| Dayforce | Eastlink, Alectra, WestJet | New scraper using the Dayforce candidate-portal API. Covers 3. |
| Phenom | OpenText, Air Canada | New scraper; Phenom pages embed job data as JSON. Covers 2. |
| SmartRecruiters | Videotron / Quebecor | Small scraper; public postings API. |
| UKG (UltiPro) | The Co-operators | Small scraper; job board JSON API. |
| Eightfold | Microsoft Canada | Microsoft's own careers API. |
| Bot protection (blocks scripts) | Telesat, Definity, CGI (Njoyn) | Investigate individually; may need a browser-based approach or be skipped. |
| Own site / not yet identified | TELUS (main), Shopify, Kinaxis, Fortis (subsidiaries post separately), Algonquin / Liberty, Beneva, Wawanesa, Tourmaline Oil, CPKC, Canada Post, TTC, Loblaw / Shoppers, Costco, Metro, Sobeys / Empire, Couche-Tard | Investigate each in a browser to find the real job listing. |

## Identified, not yet added (2026-10-13)

Oil & gas, northern Canada and engineering employers whose platform is known.
Northern and rotational roles would need a "travel OK" setting so the
location filter doesn't exclude them.

| Platform | Employers | Notes |
|---|---|---|
| iCIMS | Baffinland Iron Mines, NWT Power Corp | |
| ADP | Wataynikaneyap Power | Same `adp_wfn` scraper as Nasittuq: needs its `cid` and `ccId` values |
| UKG | LNG Canada | |
| Eightfold | Vale, Worley, Fluor | |
| Phenom | Newmont, Bechtel | |

The Glencore result (`jobs.lever.co/evr`) was its BC coal business, not the
Raglan mine. Raglan and Champion Iron are northern Quebec and mostly French.

## Check manually

Found 2026-10-13 while looking at oil & gas and northern Canada employers. The
automatic probe (`tools/find_platform.py`) couldn't identify a careers platform
for these: they run their own job sites, load jobs with JavaScript, or block
scripts. Open each in a browser, find where the job listings actually come from,
then decide how (or whether) to scrape it.

| Employer | Why it's of interest | Careers page tried | What the probe saw |
|---|---|---|---|
| Cameco | Uranium mining, northern Saskatchewan | https://www.cameco.com/careers | Page loads; no known platform |
| Rio Tinto (Diavik, IOC) | Diamonds (NWT) and iron ore (Labrador) | https://jobs.riotinto.com/ | Page loads; no known platform |
| Manitoba Hydro | Northern generation and transmission projects | https://www.hydro.mb.ca/careers/ | Page loads; no known platform |
| SaskPower | Provincial utility, northern Saskatchewan projects | https://www.saskpower.com/careers | Page loads; no known platform |
| NL Hydro | Labrador generation and transmission | https://nlhydro.com/work-with-us/ | Page loads; no known platform |
| Northwestel | Telecom across the territories (Bell subsidiary) | https://www.nwtel.ca/about-us/careers | Redirected to the consumer site |
| Government of Nunavut | Territorial government | https://www.gov.nu.ca/en/careers | Blocked (403) |
| Government of NWT | Territorial government | https://www.gov.nt.ca/careers/en | Page loads; no known platform |
| Government of Yukon | Territorial government | https://yukon.ca/en/employment/jobs | Blocked (403) |
| Stantec | Engineering firm, northern infrastructure | https://www.stantec.com/en/careers | Blocked (403) |
| WSP Canada | Engineering firm, northern infrastructure | https://www.wsp.com/en-ca/careers | Page loads; no known platform |
| AtkinsRéalis | Engineering firm (formerly SNC-Lavalin) | https://careers.atkinsrealis.com/en | Page loads; no known platform |
| PCL Construction | Construction, remote and industrial sites | https://www.pcl.com/ca/en/careers | Page loads; no known platform |
| Parkland | Fuel refining and distribution | https://www.parkland.ca/en/careers | Page loads; no known platform |
| MEG Energy | Oil sands | https://www.megenergy.com/careers | Connection error |
| Strathcona Resources | Oil and gas | https://www.strathconaresources.com/careers | Blocked (403) |

Not added deliberately:
- Laurentian Bank: postings sit behind a candidate-account portal.
- ATB Financial: Eightfold API needs authorization; Alberta-based.
- Walmart store jobs (Business Services / Healthcare categories): ~5,200 on-site roles.
- Home Depot store jobs (Onsite).

Done 2026-10-12: SuccessFactors sites without a feed (SaskTel, Pembina, ARC,
IESO, Canada Life, Celestica, VIA Rail, Dollarama via classic search pages; CN
and Bombardier via the Unify API). Two VIA Rail postings have empty job pages
(probably French-only) and are retried each run.

Done 2026-10-13: IBM (own search API, `ibm` scraper; careers.ibm.com is bot-protected) and Kyndryl (Workday).

Done 2026-10-13: Workday (Ovintiv, Whitecap, AltaGas, South Bow, ConocoPhillips,
Shell, Irving Oil, Ledcor); SuccessFactors (Gibson, Inter Pipeline, B2Gold,
Equinox Gold, Hudbay, Teck, Hatch, Aecon, Kiewit); new `taleo` scraper (Agnico
Eagle) and `adp_wfn` scraper (Nasittuq). Northern, mining and engineering
employers can be given `travel_ok: true` (see sources.yaml).

Done 2026-10-22: CAE, McGill (staff roles), uOttawa (staff roles), Ontario Health, BDC,
Interac, Ontario Teachers' (Workday); Bank of Canada (SuccessFactors feed), University of
Toronto (SuccessFactors search); MDA Space (UKG, `ultipro.ca`). New `location_hint`
setting for sources that list buildings or campuses instead of cities.

## Candidates from the 2026-10-22 expansion, not yet added

| Platform | Employers | Notes |
|---|---|---|
| Workday (config only) | PSP Investments (`investpsp.wd3`, `psp_careers`) | Montreal HQ |
| SuccessFactors (existing scrapers) | City of Toronto, Canadian Blood Services, Ericsson Canada | Find each one's career-site host first |
| iCIMS | General Dynamics Mission Systems–Canada | Ottawa defence; clearance roles |
| Eightfold | Lockheed Martin Canada | |
| Phenom | Pratt & Whitney Canada, OMERS | |
| Own site / unidentified | Calian, L3Harris, Thales Canada, Leonardo DRS, CBC/Radio-Canada, CMHC, EDC, Payments Canada, CPP Investments, SickKids, UHN, City of Ottawa, York, TMU, Concordia, Lightspeed, Nuvei, Mitel | Check manually |

## Checked 2026-10-24

Added: Telesat (Lever, Canada only), TMX Group (Workday), CBC/Radio-Canada (Workday),
City of Toronto (SuccessFactors search, `location_hint`), CMHC (SuccessFactors feed, no
`countries` because locations are bare city names; each job appears in English and French).
Note: sources.yaml had already grown past this file (CPP Investments, PSP, OMERS, NAV
CANADA, Canadian Blood Services and others were added 2026-10-22).

Verified and ready if wanted:
- City of Ottawa: `successfactors_search`, https://jobs-emplois.ottawa.ca/city-jobs, `location_hint: Ottawa, ON` (86 jobs, many part-time recreation).
- Algonquin College: Workday, https://algonquincollege.wd3.myworkdayjobs.com/CareerOpportunities, `location_hint: Ottawa, ON` (26 jobs).
- Ontario Securities Commission: Workday, https://osc.wd3.myworkdayjobs.com/OSCCareers (3 jobs; not fully tested).
- Defence Construction Canada: Taleo Business Edition (`tbe.taleo.net`); may work with the `taleo` scraper, untested.

Not usable with current scrapers:

| Reason | Employers |
|---|---|
| Eightfold | Ericsson (moved off SuccessFactors), Lockheed Martin Canada, Morgan Stanley |
| Workable | Export Development Canada |
| Phenom | Thales Canada, Air Canada |
| iCIMS | KPMG Canada |
| Dayforce | Payments Canada, Questrade, Infrastructure Ontario |
| Other platforms | Wealthsimple (Ashby), WSIB (Oracle), Carleton (Njoyn), CIRA (BambooHR), Canada Infrastructure Bank (Greenhouse), Empire Life (ADP Recruiting, not Workforce Now), SickKids (PeopleSoft) |
| Global board too big | EY Canada: SuccessFactors search with ~9,100 jobs, ~270 Canadian; exceeds the 300-page limit |
| Own site / not found | Calian, General Dynamics Mission Systems–Canada, Concordia, TMU, York, UHN, Lightspeed, Nuvei |
| Blocked (403 / bot check) | PwC Canada, Leonardo DRS, Mitel, Ontario Public Service (gojobs) |
| Mostly store jobs | LCBO (Workday) |
