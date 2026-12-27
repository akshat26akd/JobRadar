"""Read-only job search on companies' own career sites, limited to jobs in India.

Uses the public job listings these sites load themselves: no login, no browser and nothing about the user except the job
titles searched for. A company whose site can't be read is skipped and named in the run log.
"""
import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import quote

import httpx

from .. import db, matching
from ..config import COUNTRY, ssl_context
from . import html_to_text, make_job, to_iso
from .portals import record, relative_to_iso, slug

log = logging.getLogger("jha.companies")

SOURCE = "companies"
SEARCH_TITLES = 3  # job titles searched on sites that can't list all their jobs at once
# Workday refuses everyone after about 50 requests in a short time, so its companies take turns between runs. Ten need up to
# 30 requests, which leaves room to read their jobs.
WORKDAY_PER_RUN = 10
WORKDAY_TITLES = 2
FILTER_DAYS = 30
READ_LIMIT = 60  # job descriptions read per run, spread over the companies
ITEM_SECONDS = 180  # longest time for one company or one job
USER_AGENT = "JobRadar/1.0 (personal job search app)"
WORKDAY_INDIA = "c4f78be1a8f14da0ab49ce1162348a5e"  # the same on every Workday site
IN_INDIA = re.compile(r"\bIND\b|\b(?:" + "|".join(matching.INDIAN_PLACES) + r")\b", re.I)
OFFICE_CODES = {"BLR": "Bengaluru", "BNGL": "Bengaluru", "BANG": "Bengaluru", "HYD": "Hyderabad", "GGN": "Gurugram",
                "BOM": "Mumbai", "MAA": "Chennai", "PNQ": "Pune"}


@dataclass(frozen=True)
class Company:
    name: str
    system: str  # the job system behind the career site, a key of LIST and READ
    site: str


def _all(system: str, listing: str) -> list[Company]:
    """'Name = site; Name = site' -> companies"""
    pairs = (entry.split("=") for entry in listing.split(";"))
    return [Company(name.strip(), system, site.strip()) for name, site in pairs]


# Checked on 27 Dec 2026. Meta and Goldman Sachs are left out because their sites forbid automated reading.
COMPANIES = [
    Company("Amazon", "amazon", "www.amazon.jobs"),
    Company("Google", "google", "www.google.com"),
    Company("Apple", "apple", "jobs.apple.com"),
    *_all("eightfold", """
        Microsoft = apply.careers.microsoft.com microsoft.com; Qualcomm = careers.qualcomm.com qualcomm.com;
        Ericsson = jobs.ericsson.com ericsson.com; Infineon Technologies = jobs.infineon.com infineon.com;
        Lam Research = careers.lamresearch.com lamresearch.com; Vodafone = jobs.vodafone.com vodafone.com;
        Applied Materials = careers.appliedmaterials.com appliedmaterials.com; Dolby = jobs.dolby.com dolby.com;
        Eaton = eaton.eightfold.ai eaton.com"""),
    *_all("eightfold_old", "HSBC = portal.careers.hsbc.com hsbc.com; Netflix = explore.jobs.netflix.net netflix.com"),
    # host, site number, id of India in its list of places
    *_all("oracle", """
        JPMorganChase = jpmc.fa.oraclecloud.com CX_1001 300000000289360;
        Oracle = eeho.fa.us2.oraclecloud.com CX_45001 300000000106947;
        Nokia = fa-evmr-saasfaprod1.fa.ocs.oraclecloud.com CX_1 300000000471745;
        Honeywell = ibqbjb.fa.ocs.oraclecloud.com CX_1 300000000469485;
        Texas Instruments = edbz.fa.us2.oraclecloud.com CX 300000000361484;
        Akamai Technologies = fa-extu-saasfaprod1.fa.ocs.oraclecloud.com CX_1 300000000469285;
        Vertiv = egup.fa.us2.oraclecloud.com CX_1 300000000269771"""),
    # tenant.server/site
    *_all("workday", """
        NVIDIA = nvidia.wd5/NVIDIAExternalCareerSite; Salesforce = salesforce.wd12/External_Career_Site;
        Adobe = adobe.wd5/external_experienced; Intel = intel.wd1/External; Cisco = cisco.wd5/Cisco_Careers;
        Walmart = walmart.wd504/WalmartExternal; Samsung = sec.wd3/Samsung_Careers; HP = hp.wd5/ExternalCareerSite;
        Hewlett Packard Enterprise = hpe.wd5/Jobsathpe; Broadcom = broadcom.wd1/External_Career;
        Micron Technology = micron.wd1/External; Red Hat = redhat.wd5/jobs; PayPal = paypal.wd1/jobs;
        Mastercard = mastercard.wd1/CorporateCareers; Visa = visa.wd5/Visa; eBay = ebay.wd5/apply;
        Expedia Group = expedia.wd108/search; Target = target.wd5/targetcareers; Disney = disney.wd5/disneycareer;
        Accenture = accenture.wd103/AccentureCareers; PwC = pwc.wd3/Global_Experienced_Careers; Citi = citi.wd5/2;
        Wells Fargo = wf.wd1/WellsFargoJobs; Barclays = barclays.wd3/External_Career_Site_Barclays;
        Deutsche Bank = db.wd3/DBWebsite; Morgan Stanley = ms.wd5/External; BlackRock = blackrock.wd1/BlackRock_Professional;
        State Street = statestreet.wd1/Global; Northern Trust = ntrs.wd1/northerntrust; LSEG = lseg.wd3/Careers;
        Fidelity Investments = fmr.wd1/FidelityCareers; FIS = fis.wd5/SearchJobs; Fiserv = fiserv.wd5/EXT;
        S&P Global = spgi.wd5/SPGI_Careers; Thomson Reuters = thomsonreuters.wd5/External_Career_Site;
        CrowdStrike = crowdstrike.wd5/crowdstrikecareers; Proofpoint = proofpoint.wd5/ProofpointCareers;
        Zendesk = zendesk.wd1/zendesk; Guidewire Software = guidewire.wd5/external; Sprinklr = sprinklr.wd1/careers;
        Cadence = cadence.wd1/External_Careers; Analog Devices = analogdevices.wd1/External; KLA = kla.wd1/Search;
        Marvell Technology = marvell.wd1/MarvellCareers2; Motorola Solutions = motorolasolutions.wd5/Careers;
        Equinix = equinix.wd1/External; Philips = philips.wd3/jobs-and-careers; GE HealthCare = gehc.wd5/GEHC_ExternalSite;
        GE Vernova = gevernova.wd5/Vernova_ExternalSite; Hitachi = hitachi.wd1/hitachi; RTX = globalhr.wd5/REC_RTX_Ext_Gateway;
        Boeing = boeing.wd1/EXTERNAL_CAREERS; Caterpillar = cat.wd5/CaterpillarCareers; 3M = 3m.wd1/Search;
        Maersk = maersk.wd3/Maersk_Careers; Shell = shell.wd3/ShellCareers; AstraZeneca = astrazeneca.wd3/Careers;
        Novartis = novartis.wd3/Novartis_Careers; Pfizer = pfizer.wd1/PfizerCareers; Medtronic = medtronic.wd1/MedtronicCareers;
        athenahealth = athenahealth.wd1/External"""),
    *_all("greenhouse", """
        Airbnb = airbnb; Stripe = stripe; Databricks = databricks; MongoDB = mongodb; Datadog = datadog; GitLab = gitlab;
        Elastic = elastic; Okta = okta; Twilio = twilio; Coinbase = coinbase; Figma = figma; Zscaler = zscaler; Rubrik = rubrik;
        Pure Storage = purestorage; Roblox = roblox; Block = block; Razorpay = razorpaysoftwareprivatelimited; Groww = groww;
        InMobi = inmobi; Druva = druva; Sumo Logic = sumologic; New Relic = newrelic; Fivetran = fivetran; Samsara = samsara;
        Toast = toast; Waymo = waymo; Anthropic = anthropic; Netskope = netskope; Commvault = commvault; Sigmoid = sigmoid;
        Mixpanel = mixpanel; Braze = braze; Zuora = zuora; Celonis = celonis; HackerRank = hackerrank; Adyen = adyen;
        Agoda = agoda; Duolingo = duolingo; Rockstar Games = rockstargames; JFrog = jfrog; LaunchDarkly = launchdarkly;
        Harness = harnessinc; SingleStore = singlestore; Yugabyte = yugabyte; Starburst = starburst; Cloudflare = cloudflare;
        Dropbox = dropbox; Pinterest = pinterest; Reddit = reddit; Lyft = lyft; Asana = asana; Grafana Labs = grafanalabs;
        Canonical = canonical"""),
    *_all("lever", """
        CRED = cred; Meesho = meesho; Paytm = paytm; Zeta = zeta; FamPay = fampay; Mindtickle = mindtickle; Hevo Data = hevodata;
        Nium = nium; Coupa Software = coupa; Veeva Systems = veeva"""),
    *_all("ashby", """
        OpenAI = openai; Notion = notion; Snowflake = snowflake; Harvey = harvey; Sarvam AI = sarvam; ElevenLabs = elevenlabs;
        Atlan = atlan; Zapier = zapier; Airwallex = airwallex; UiPath = uipath"""),
    *_all("smartrecruiters", """
        Bosch = BoschGroup; Swiggy = Swiggy; Freshworks = Freshworks; Nagarro = Nagarro1; Experian = Experian;
        NielsenIQ = NielsenIQ; AbbVie = AbbVie; Western Digital = WesternDigital; Continental = Continental; Ubisoft = Ubisoft2"""),
]


class Busy(Exception):
    """The site keeps asking for fewer requests."""


class Web:
    """Paced requests. Companies on the same job system share its speed limit, so `by_system` lets them take turns."""

    GAPS = {"workday": 1.0, "eightfold": 2.0, "eightfold_old": 2.0}  # seconds before each request to a system
    WAITS = (20,)  # seconds to back off when a site says there were too many requests

    def __init__(self, http: httpx.AsyncClient):
        self.http = http

    async def get(self, system: str, url: str, body: dict | None = None) -> httpx.Response:
        for wait in (*self.WAITS, None):
            await asyncio.sleep(self.GAPS.get(system, 0.3))
            response = await self.http.request("POST" if body is not None else "GET", url, json=body)
            if response.status_code == 200:
                return response
            if response.status_code != 429:
                raise ValueError(f"HTTP {response.status_code}")
            if wait:
                await asyncio.sleep(wait)
        raise Busy("too many requests")

    async def json(self, system: str, url: str, body: dict | None = None) -> Any:
        return (await self.get(system, url, body)).json()


async def by_system(items: list, system: Callable[[Any], str], work: Callable[[Any], Any], failed: Callable[[Any], None]) -> None:
    """Runs `work` on every item: one at a time within a job system, all systems side by side.

    An item that fails is reported and skipped. A system that stays busy for two items is left alone until the next run.
    """
    groups: dict[str, list] = {}
    for item in items:
        groups.setdefault(system(item), []).append(item)

    async def take_turns(group: list) -> None:
        busy = 0
        for item in group:
            if busy == 2:
                failed(item)
                continue
            try:
                await asyncio.wait_for(work(item), ITEM_SECONDS)
                busy = 0
            except Exception as exc:  # noqa: BLE001 - one site that is down or has changed shouldn't stop the others
                log.info("%s could not be read", item.name if isinstance(item, Company) else item["url"], exc_info=True)
                busy = busy + 1 if isinstance(exc, Busy) else 0
                failed(item)

    async with asyncio.TaskGroup() as tasks:
        for group in groups.values():
            tasks.create_task(take_turns(group))


def _place(text: str | None) -> str:
    """The location, with the city added if the site only gives an office code such as 'IND-BLR-Tower 2'."""
    text = " ".join((text or "").split())
    if not matching.cities({"location": text}):
        city = next((name for code, name in OFFICE_CODES.items() if re.search(rf"\b{code}\b", text)), "")
        text = f"{city} ({text})" if city else text
    return text


def _job(c: Company, job_id: Any, title: str, places: list[str], url: str, **more) -> dict:
    """`_open_place` marks a job whose cities are only known after reading it. `_text` holds a description that came
    with the search results; it is kept apart so jobs that arrive without one are ranked fairly."""
    text = more.pop("text", "")
    local = [p for p in places if IN_INDIA.search(p)] or places
    location = "; ".join(dict.fromkeys(_place(p) for p in local if p))[:200]
    job = make_job(source=SOURCE, external_id=f"{slug(c.name)}:{job_id}", company=c.name, title=" ".join((title or "").split()),
                   location=location, url=url, **{"remote": "remote" in location.lower(), **more})
    return {**job, "_company": c, "_text": text, "_open_place": False}


# ---------------- one search and one reader per job system ----------------
# LIST returns a company's jobs in India. READ returns the full description and may correct the location.

async def _greenhouse(web: Web, c: Company, titles: list[str]) -> list[dict]:
    data = await web.json(c.system, f"https://boards-api.greenhouse.io/v1/boards/{c.site}/jobs")
    return [_job(c, j["id"], j["title"], [j["location"]["name"]], j["absolute_url"], posted_at=to_iso(j.get("first_published")))
            for j in data["jobs"] if IN_INDIA.search(j["location"]["name"] or "")]


async def _greenhouse_read(web: Web, c: Company, job: dict) -> str:
    job_id = job["external_id"].split(":")[1]
    data = await web.json(c.system, f"https://boards-api.greenhouse.io/v1/boards/{c.site}/jobs/{job_id}")
    return html_to_text(data.get("content"))


async def _lever(web: Web, c: Company, titles: list[str]) -> list[dict]:
    jobs = []
    for j in await web.json(c.system, f"https://api.lever.co/v0/postings/{c.site}?mode=json"):
        info = j.get("categories") or {}
        places = info.get("allLocations") or [info.get("location") or ""]
        if j.get("country") != "IN" and not any(IN_INDIA.search(p or "") for p in places):
            continue
        text = "\n\n".join([j.get("descriptionPlain") or "", *(f"{x.get('text')}\n{html_to_text(x.get('content'))}"
                                                                for x in j.get("lists") or []), j.get("additionalPlain") or ""])
        jobs.append(_job(c, j["id"], j["text"], places, j["hostedUrl"], posted_at=to_iso(j.get("createdAt")), text=text,
                         remote=j.get("workplaceType") == "remote"))
    return jobs


async def _ashby(web: Web, c: Company, titles: list[str]) -> list[dict]:
    jobs = []
    for j in (await web.json(c.system, f"https://api.ashbyhq.com/posting-api/job-board/{c.site}"))["jobs"]:
        places = [j.get("location") or "", *((x.get("location") or "") for x in j.get("secondaryLocations") or [])]
        if any(IN_INDIA.search(p) for p in places):
            jobs.append(_job(c, j["id"], j["title"], places, j["jobUrl"], posted_at=to_iso(j.get("publishedAt")),
                             text=j.get("descriptionPlain") or "", remote=j.get("workplaceType") == "Remote"))
    return jobs


async def _smartrecruiters(web: Web, c: Company, titles: list[str]) -> list[dict]:
    jobs = []
    for title in titles:
        data = await web.json(c.system, f"https://api.smartrecruiters.com/v1/companies/{c.site}/postings?country=in&limit=100"
                                        f"&q={quote(title)}")
        for j in data["content"]:
            place = j.get("location") or {}
            jobs.append(_job(c, j["id"], j["name"], [f"{(place.get('city') or '').title()}, {COUNTRY}".strip(", ")],
                             f"https://jobs.smartrecruiters.com/{c.site}/{j['id']}", posted_at=to_iso(j.get("releasedDate")),
                             remote=bool(place.get("remote"))))
    return jobs


async def _smartrecruiters_read(web: Web, c: Company, job: dict) -> str:
    job_id = job["external_id"].split(":")[1]
    data = await web.json(c.system, f"https://api.smartrecruiters.com/v1/companies/{c.site}/postings/{job_id}")
    parts = (data.get("jobAd") or {}).get("sections") or {}
    return "\n\n".join(f"{p.get('title')}\n{html_to_text(p.get('text'))}" for p in parts.values() if p.get("text"))


def _workday_api(c: Company) -> str:
    host, site = c.site.split("/")
    return f"https://{host}.myworkdayjobs.com/wday/cxs/{host.split('.')[0]}/{site}"


def workday_filter(facets: list[dict]) -> dict:
    """The site's own filter for India, or else for all its Indian offices. Sites ignore filters they don't have, so
    this can't be assumed. {} if the site has no jobs in India."""
    def values(items):
        for f in items:
            for v in f.get("values") or []:
                if "values" in v:
                    yield from values([v])
                elif v.get("id"):
                    yield f["facetParameter"], v["id"], (v.get("descriptor") or "").strip()

    offices: dict[str, list[str]] = {}
    for name, value, label in values(facets):
        if value == WORKDAY_INDIA or label.lower() == COUNTRY.lower():
            return {name: [value]}
        if IN_INDIA.search(label):
            offices.setdefault(name, []).append(value)
    best = max(offices, key=lambda k: len(offices[k]), default=None)
    return {best: offices[best]} if best else {}


async def _workday(web: Web, c: Company, titles: list[str]) -> list[dict]:
    api = _workday_api(c)
    since = (datetime.now(timezone.utc) - timedelta(days=FILTER_DAYS)).isoformat()
    saved = db.one("SELECT filter_json FROM company_sites WHERE site=? AND filter_at >= ?", (c.site, since))
    if saved:
        only_india = json.loads(saved["filter_json"])
    else:
        first = await web.json(c.system, api + "/jobs", {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
        only_india = workday_filter(first.get("facets") or [])
        if only_india:
            db.execute("INSERT INTO company_sites (site, filter_json, filter_at) VALUES (?, ?, ?) ON CONFLICT(site) DO UPDATE "
                       "SET filter_json=excluded.filter_json, filter_at=excluded.filter_at",
                       (c.site, json.dumps(only_india), db.now()))
    jobs = []
    for title in titles[:WORKDAY_TITLES] if only_india else []:
        data = await web.json(c.system, api + "/jobs", {"appliedFacets": only_india, "limit": 20, "offset": 0,
                                                        "searchText": title})
        for j in data.get("jobPostings") or []:
            if not j.get("externalPath") or not j.get("title"):
                continue
            place = j.get("locationsText") or ""
            unclear = not matching.cities({"location": _place(place)}) and "remote" not in place.lower()
            job = _job(c, j["externalPath"].rsplit("_", 1)[-1], j["title"], [place],
                       api.split("/wday/")[0] + "/" + c.site.split("/")[1] + j["externalPath"],
                       posted_at=relative_to_iso(j.get("postedOn") or ""))
            jobs.append({**job, "_open_place": unclear, "_path": j["externalPath"]})
    return jobs


async def _workday_read(web: Web, c: Company, job: dict) -> str:
    info = (await web.json(c.system, _workday_api(c) + job["_path"]))["jobPostingInfo"]
    places = [info.get("location") or "", *(info.get("additionalLocations") or [])]
    local = [p for p in places if matching.cities({"location": _place(p)}) or IN_INDIA.search(p)]
    job["location"] = "; ".join(dict.fromkeys(map(_place, local)))[:200] or _place(places[0]) or COUNTRY
    job["remote"] = "remote" in f"{job['location']} {info.get('remoteType') or ''}".lower()
    return html_to_text(info.get("jobDescription"))


async def _eightfold(web: Web, c: Company, titles: list[str]) -> list[dict]:
    host, domain = c.site.split()
    jobs = []
    for title in titles:
        data = await web.json(c.system, f"https://{host}/api/pcsx/search?domain={domain}&query={quote(title)}"
                                        f"&location={COUNTRY}&start=0")
        jobs += [_job(c, j["id"], j["name"], j.get("locations") or j.get("standardizedLocations") or [],
                      f"https://{host}/careers/job/{j['id']}", posted_at=to_iso(j.get("postedTs")),
                      remote=j.get("workLocationOption") == "remote") for j in data["data"]["positions"]]
    return jobs


async def _eightfold_read(web: Web, c: Company, job: dict) -> str:
    host, domain = c.site.split()
    job_id = job["external_id"].split(":")[1]
    data = await web.json(c.system, f"https://{host}/api/pcsx/position_details?position_id={job_id}&domain={domain}&hl=en")
    return html_to_text(data["data"].get("jobDescription"))


async def _eightfold_old(web: Web, c: Company, titles: list[str]) -> list[dict]:
    host, domain = c.site.split()
    jobs = []
    for title in titles:
        data = await web.json(c.system, f"https://{host}/api/apply/v2/jobs?domain={domain}&query={quote(title)}"
                                        f"&location={COUNTRY}&start=0&num=10")
        jobs += [_job(c, j["id"], j["name"], j.get("locations") or [j.get("location") or ""],
                      f"https://{host}/careers/job/{j['id']}", posted_at=to_iso(j.get("t_create")),
                      remote=j.get("work_location_option") == "remote") for j in data["positions"]]
    return jobs


async def _eightfold_old_read(web: Web, c: Company, job: dict) -> str:
    host, domain = c.site.split()
    job_id = job["external_id"].split(":")[1]
    data = await web.json(c.system, f"https://{host}/api/apply/v2/jobs/{job_id}?domain={domain}")
    return html_to_text(data.get("job_description"))


async def _oracle(web: Web, c: Company, titles: list[str]) -> list[dict]:
    host, site, india = c.site.split()
    jobs = []
    for title in titles:
        words = quote(re.sub(r"[^\w\s+#./-]", " ", title))  # commas and semicolons separate the options below
        data = await web.json(c.system, f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                                        f"&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},limit=25,"
                                        f"locationId={india},keyword={words},sortBy=RELEVANCY")
        for j in (data.get("items") or [{}])[0].get("requisitionList") or []:
            places = [j.get("PrimaryLocation") or "", *((x.get("Name") or "") for x in j.get("secondaryLocations") or [])]
            jobs.append(_job(c, j["Id"], j["Title"], places,
                             f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{j['Id']}",
                             posted_at=to_iso(j.get("PostedDate")), remote="remote" in (j.get("WorkplaceType") or "").lower()))
    return jobs


async def _oracle_read(web: Web, c: Company, job: dict) -> str:
    host, site, _ = c.site.split()
    job_id = quote('"' + job["external_id"].split(":")[1] + '"')
    data = await web.json(c.system, f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all"
                                    f"&onlyData=true&finder=ById;Id={job_id},siteNumber={site}")
    info = data["items"][0]
    return "\n\n".join(filter(None, (html_to_text(info.get(k)) for k in (
        "ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr"))))


async def _amazon(web: Web, c: Company, titles: list[str]) -> list[dict]:
    jobs = []
    for title in titles:
        data = await web.json(c.system, f"https://{c.site}/en/search.json?base_query={quote(title)}"
                                        "&normalized_country_code%5B%5D=IND&result_limit=50&offset=0&sort=relevant")
        for j in data["jobs"]:
            try:
                posted = datetime.strptime(" ".join(j["posted_date"].split()), "%B %d, %Y").date().isoformat()
            except (KeyError, ValueError, AttributeError):
                posted = None
            text = "\n\n".join([html_to_text(j.get("description")),
                                "Basic qualifications\n" + html_to_text(j.get("basic_qualifications")),
                                "Preferred qualifications\n" + html_to_text(j.get("preferred_qualifications"))])
            jobs.append(_job(c, j["id_icims"], j["title"], [j.get("normalized_location") or j.get("location") or ""],
                             f"https://{c.site}{j['job_path']}", posted_at=to_iso(posted), text=text))
    return jobs


async def _google(web: Web, c: Company, titles: list[str]) -> list[dict]:
    """Only the first result page, because Google asks programs not to open the others."""
    base = f"https://{c.site}/about/careers/applications/jobs/results/"
    jobs = []
    for title in titles:
        page = (await web.get(c.system, f"{base}?location={COUNTRY}&q={quote(title)}")).text
        block = re.search(r"AF_initDataCallback\(\{key: 'ds:1'.*?data:(.*?), sideChannel", page, re.S)
        if not block:
            raise ValueError("the page has changed")
        for j in json.loads(block.group(1))[0] or []:
            text = "\n\n".join(html_to_text(j[i][1]) for i in (10, 3, 4) if j[i] and j[i][1])
            jobs.append(_job(c, j[0], j[1], [p[0] for p in j[9] or []], base + j[0],
                             posted_at=to_iso(j[12][0] if j[12] else None), text=text))
    return jobs


def _apple_data(page: str) -> dict:
    block = re.search(r'__staticRouterHydrationData = JSON\.parse\("(.*?)"\);', page, re.S)
    if not block:
        raise ValueError("the page has changed")
    return json.loads(json.loads(f'"{block.group(1)}"'))["loaderData"]


async def _apple(web: Web, c: Company, titles: list[str]) -> list[dict]:
    jobs = []
    for title in titles:
        page = (await web.get(c.system, f"https://{c.site}/en-in/search?location=india-INDC&search={quote(title)}")).text
        jobs += [_job(c, j["positionId"], j["postingTitle"], [f"{p.get('name')}, {p.get('countryName')}" for p in j["locations"]],
                      f"https://{c.site}/en-in/details/{j['positionId']}/{j.get('transformedPostingTitle') or ''}",
                      posted_at=to_iso(j.get("postDateInGMT")), remote=bool(j.get("homeOffice")))
                 for j in _apple_data(page)["search"]["searchResults"]]
    return jobs


async def _apple_read(web: Web, c: Company, job: dict) -> str:
    details = _apple_data((await web.get(c.system, job["url"])).text)["jobDetails"]
    info = details.get("jobsData") or details
    return "\n\n".join(f"{label}\n{info[key]}" for key, label in (
        ("jobSummary", "About the role"), ("description", "Description"), ("responsibilities", "Responsibilities"),
        ("minimumQualifications", "Minimum qualifications"), ("preferredQualifications", "Preferred qualifications"))
        if isinstance(info.get(key), str) and info[key])


LIST = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby, "smartrecruiters": _smartrecruiters,
        "workday": _workday, "eightfold": _eightfold, "eightfold_old": _eightfold_old, "oracle": _oracle,
        "amazon": _amazon, "google": _google, "apple": _apple}
READ = {"greenhouse": _greenhouse_read, "smartrecruiters": _smartrecruiters_read, "workday": _workday_read,
        "eightfold": _eightfold_read, "eightfold_old": _eightfold_old_read, "oracle": _oracle_read, "apple": _apple_read}


# ---------------- one run ----------------

def whose_turn(companies: list[Company]) -> list[Company]:
    """All companies, except that only the Workday ones searched longest ago get a turn."""
    last = {r["site"]: r["searched_at"] or "" for r in db.query("SELECT site, searched_at FROM company_sites")}
    waiting = sorted((c for c in companies if c.system == "workday"), key=lambda c: last.get(c.site, ""))
    return [c for c in companies if c.system != "workday"] + waiting[:WORKDAY_PER_RUN]


def _had_turn(c: Company) -> None:
    db.execute("INSERT INTO company_sites (site, searched_at) VALUES (?, ?) ON CONFLICT(site) DO UPDATE SET "
               "searched_at=excluded.searched_at", (c.site, db.now()))


def _spread(jobs: list[dict]) -> list[dict]:
    """Every company's best job first, then every company's second best, so one big company can't fill the list."""
    seen: dict[str, int] = {}
    turns = []
    for job in jobs:
        seen[job["company"]] = seen.get(job["company"], 0) + 1
        turns.append(seen[job["company"]])
    return [job for _, job in sorted(zip(turns, jobs), key=lambda x: x[0])]


async def run(user_id: int, prefs: dict, profile: dict, shortlist: Callable[[list[dict]], list[dict]],
              fits: Callable[[dict], bool], emit: Callable[..., None], progress: Callable[[str], None],
              save: Callable[[list[dict]], None]) -> None:
    """Search all companies, read the most promising jobs and save those, plus the ones found in earlier runs."""
    if SOURCE not in (prefs.get("portals") or []) or not prefs.get("portal_risk_ack"):
        return
    titles = (prefs.get("target_roles") or profile.get("suggested_roles") or [])[:5]
    if not titles:
        emit("Company sites skipped: add target job titles in Settings", "warn")
        return
    skip = [x.lower().strip() for x in prefs.get("exclude_companies") or [] if x.strip()]
    chosen = whose_turn([c for c in COMPANIES if not any(x in c.name.lower() for x in skip)])
    wanted = titles + list(prefs.get("title_keywords") or [])
    known = {r["external_id"] for r in db.query("SELECT external_id FROM jobs WHERE user_id=? AND source=?", (user_id, SOURCE))}
    found: dict[str, dict] = {}
    read: list[dict] = []
    failed: list[str] = []
    done = 0

    async def search(c: Company) -> None:
        nonlocal done
        done += 1
        progress(f"Company sites: searching {done} of {len(chosen)}")
        try:
            jobs = await LIST[c.system](web, c, titles[:SEARCH_TITLES])
        except Busy:
            raise  # keeps its turn for the next run
        except Exception:
            _had_turn(c)
            raise
        _had_turn(c)
        for job in jobs:
            if job["title"] and matching.title_matches(job["title"], wanted):
                found.setdefault(job["external_id"], job)

    async def open_job(job: dict) -> None:
        c = job["_company"]
        text = job["_text"] or await READ[c.system](web, c, job)
        if text.strip():
            job["description"] = text.strip()[:8000]
            read.append(job)
        progress(f"Company sites: {len(read)} of the best jobs read")

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(40, connect=15), verify=ssl_context(), follow_redirects=True,
                                     headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.8"}) as http:
            web = Web(http)
            await by_system(chosen, lambda c: c.system, search, lambda c: failed.append(c.name))
            fresh = [j for key, j in found.items() if key not in known]
            city = next((x for x in prefs.get("locations") or [] if x.strip().lower() != COUNTRY.lower()), COUNTRY)
            for job in fresh:
                if job["_open_place"]:
                    job["location"] = city  # assume it fits; reading it shows the real place
            best = _spread(shortlist(fresh))[:READ_LIMIT]
            await by_system(best, lambda j: j["_company"].system, open_job, lambda j: None)
        good = sum(map(fits, read))
        msg = (f"{len(found)} jobs with your titles at {len({j['company'] for j in found.values()})} of the {len(chosen)} companies searched, "
               f"{len(fresh)} new, {len(read)} of the best {len(best)} read in full, {good} suitable")
        emit(f"Company sites: {msg}")
        if failed:
            names = sorted(failed)
            more = f" and {len(names) - 12} more" if len(names) > 12 else ""
            emit(f"Company sites that couldn't be read this time: {', '.join(names[:12])}{more}", "warn")
        record(user_id, SOURCE, msg)
    finally:
        # Jobs that weren't read are left out, so the next run looks at them again.
        save(read + [{**j, "description": ""} for key, j in found.items() if key in known])
