"""Real logos of job portals and companies.

Each icon comes once from the site it belongs to, or from Google's icon service if that site has none, and is then kept in the data folder, so none are part of this project. Only the
addresses below are used; every one was looked at, last on 30 Dec 2026. A name without an icon keeps its coloured letter.
"""
import asyncio
import html
import logging
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from ..core.config import DATA_DIR, ssl_context
from ..search.companies.listing import COMPANIES
from ..search.matching import company_key
from .common import require_user, templates

log = logging.getLogger("jobradar.logos")
router = APIRouter()

FOLDER = DATA_DIR / "logos"
MOST_BYTES = 600_000
RETRY_SECONDS = 1800
TYPES = {"png": "image/png", "ico": "image/x-icon", "jpg": "image/jpeg", "webp": "image/webp", "gif": "image/gif", "svg": "image/svg+xml"}

# A full address is used as it is; for a website, the icon it names is looked up.
SITES = {
    "linkedin": "www.linkedin.com", "naukri": "www.naukri.com", "indeed": "in.indeed.com", "instahyre": "www.instahyre.com",
    "wellfound": "wellfound.com", "google-search": "www.google.com",
    "gmail": "https://www.gstatic.com/images/branding/product/2x/gmail_2020q4_48dp.png",
    "gemini": "https://www.gstatic.com/images/branding/product/2x/gemini_48dp.png",
}
# Companies whose website isn't simply www.<name>.com
WEBSITES = """Infineon Technologies = infineon.com; JPMorganChase = jpmorganchase.com; Texas Instruments = ti.com; Akamai Technologies = akamai.com;
Hewlett Packard Enterprise = hpe.com; Micron Technology = micron.com; Expedia Group = expedia.com; Citi = citigroup.com; Barclays = home.barclays;
Deutsche Bank = db.com; Fidelity Investments = fidelity.com; FIS = fisglobal.com; Analog Devices = analog.com; Caterpillar = cat.com;
Block = https://block.xyz; Groww = groww.in; Harness = harness.io; Starburst = starburst.io; Grafana Labs = grafana.com; FalconX = falconx.io;
Observe.AI = observe.ai; CRED = cred.club; Zeta = zeta.tech; FamPay = famapp.in; Hevo Data = hevodata.com; Veeva Systems = veeva.com;
Acceldata = acceldata.io; Outreach = outreach.io; Notion = notion.so; Harvey = harvey.ai; ElevenLabs = elevenlabs.io; Kong = konghq.com;
GitLab = about.gitlab.com; Elastic = elastic.co; Disney = thewaltdisneycompany.com;
Tata Consultancy Services = tcs.com; TCS = tcs.com; Infosys = infosys.com; Wipro = wipro.com; HCLTech = hcltech.com; HCL = hcltech.com;
Tech Mahindra = techmahindra.com; Cognizant = cognizant.com; Capgemini = capgemini.com; IBM = ibm.com; LTIMindtree = ltimindtree.com;
Deloitte = deloitte.com; EY = ey.com; Siemens = siemens.com; Flipkart = flipkart.com; PhonePe = phonepe.com; Zomato = zomato.com;
Eternal = eternal.com; Uber = uber.com; Atlassian = atlassian.com; Myntra = myntra.com; Persistent Systems = persistent.com;
Mphasis = mphasis.com; Hexaware = hexaware.com; Coforge = coforge.com; Virtusa = virtusa.com; Thoughtworks = thoughtworks.com;
GlobalLogic = globallogic.com; Zoho = zoho.com; Postman = postman.com; BrowserStack = browserstack.com; Ola = olacabs.com;
Dell = dell.com; AMD = amd.com; Goldman Sachs = goldmansachs.com; American Express = americanexpress.com; Meta = meta.com;
Reliance Jio = jio.com; HDFC Bank = hdfcbank.com; ICICI Bank = icicibank.com; Mercedes-Benz = mercedes-benz.com;
Schneider Electric = se.com; Walmart Global Tech = walmart.com; Birlasoft = birlasoft.com; Tata Elxsi = tataelxsi.com; UST = ust.com;
NTT DATA = nttdata.com; DXC = dxc.com; Synechron = synechron.com; Zensar = zensar.com; L&T Technology Services = ltts.com;
ServiceNow = servicenow.com; OpenRouter = openrouter.ai; Groq = groq.com; DeepSeek = deepseek.com"""
# Their own sites refuse, have no icon, or have one that can't be seen on a light background. Google's icon service has a good one.
FROM_GOOGLE = """3M = 3m.com; 6sense = 6sense.com; AbbVie = abbvie.com; AstraZeneca = astrazeneca.com; Celonis = celonis.com; Coupa Software = coupa.com;
Coupang = aboutcoupang.com; Databricks = databricks.com; Duolingo = duolingo.com; Guidewire Software = guidewire.com; Intel = intel.com;
Lam Research = lamresearch.com; Marvell Technology = marvell.com; Novartis = novartis.com; Payoneer = payoneer.com; Pfizer = pfizer.com;
S&P Global = spglobal.com; Samsara = samsara.com; Sarvam AI = sarvam.ai; Snowflake = snowflake.com; Swiggy = swiggy.com; Toast = toasttab.com;
Visa = visa.com; Western Digital = westerndigital.com"""
GOOGLE_ICON = "https://www.google.com/s2/favicons?sz=64&domain="
WITHOUT = {company_key("State Street")}


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", company_key(name)).strip("-")


def _add_companies() -> None:
    def pairs(text: str) -> dict[str, str]:
        return dict((part.strip() for part in entry.split("=", 1)) for entry in text.split(";"))

    known = pairs(WEBSITES) | {name: GOOGLE_ICON + site for name, site in pairs(FROM_GOOGLE).items()}
    for name in dict.fromkeys([*known, *(c.name for c in COMPANIES)]):
        if company_key(name) in WITHOUT:
            continue
        site = known.get(name) or re.sub(r"[^a-z0-9]", "", name.lower()) + ".com"
        SITES[f"co-{_slug(name)}"] = site if site.startswith("https://") or site.count(".") > 1 else f"www.{site}"


_add_companies()


def logo_key(company: str | None) -> str:
    """The key of a company's logo, or '' if there is none."""
    key = f"co-{_slug(company or '')}"
    return key if key in SITES else ""


templates.env.filters["logo_key"] = logo_key


# ---------------- fetching ----------------

_failed: dict[str, float] = {}  # key -> when it may be tried again
_running: dict[str, asyncio.Task] = {}
_slots = asyncio.Semaphore(6)


def _saved(key: str) -> Path | None:
    return next((p for ext in TYPES if (p := FOLDER / f"{key}.{ext}").is_file()), None)


def image_type(data: bytes) -> str | None:
    """Judged by content, because sites also answer with a web page instead of an icon."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\0\0\1\0"):
        return "ico"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"GIF8"):
        return "gif"
    start = data[:1500].lstrip().lower()
    return "svg" if b"<svg" in start and not start.startswith(b"<!doctype html") and b"<html" not in start else None


def icon_links(page: str, base: str) -> list[str]:
    """The icons a page names, best first: large ones made for phones, then drawings, then small ones."""
    found = []
    for tag in re.findall(r"<link\b[^>]*>", page, re.I):
        attrs = {name.lower(): html.unescape(value) for name, _, value in re.findall(r"([\w-]+)\s*=\s*([\"'])(.*?)\2", tag, re.S)}
        rel, href = attrs.get("rel", "").lower(), attrs.get("href", "")
        if "icon" not in rel or "mask" in rel or not href or href.startswith("data:"):
            continue
        size = int((re.search(r"\d+", attrs.get("sizes", "")) or [0])[0])
        rank = 1 if "apple" in rel else 2 if ".svg" in href else 3 if size >= 48 else 4
        found.append((rank, -size, urljoin(base, href)))
    return [url for *_, url in sorted(found) if urlsplit(url).scheme == "https"]


async def _fetch(key: str) -> None:
    site = SITES[key]
    async with _slots, httpx.AsyncClient(timeout=httpx.Timeout(12, connect=8), verify=ssl_context(), follow_redirects=True,
                                         headers={"User-Agent": "JobRadar/1.0 (personal job search app)",
                                                  "Accept": "text/html,image/*;q=0.9,*/*;q=0.5"}) as http:
        home = site if site.startswith("https://") else f"https://{site}"
        if urlsplit(home).path:
            urls = [home]
        else:
            urls = []
            try:
                page = await http.get(home + "/")
                home = "https://" + urlsplit(str(page.url)).netloc
                if page.status_code == 200:
                    urls = icon_links(page.text[:MOST_BYTES], str(page.url))[:3]
            except httpx.HTTPError:
                pass
            urls += [f"{home}/apple-touch-icon.png", f"{home}/favicon.ico"]
        for url in urls:
            try:
                answer = await http.get(url)
            except httpx.HTTPError:
                continue
            kind = image_type(answer.content) if answer.status_code == 200 else None
            if kind and 70 < len(answer.content) <= MOST_BYTES:
                FOLDER.mkdir(parents=True, exist_ok=True)
                part = FOLDER / f"{key}.part"
                part.write_bytes(answer.content)
                part.replace(FOLDER / f"{key}.{kind}")
                return
    _failed[key] = time.monotonic() + RETRY_SECONDS


def _start(key: str) -> None:
    async def work() -> None:
        try:
            await _fetch(key)
        except Exception:  # noqa: BLE001 - only a picture
            log.info("no logo for %s", key, exc_info=True)
            _failed[key] = time.monotonic() + RETRY_SECONDS
        finally:
            _running.pop(key, None)

    _running[key] = asyncio.create_task(work())


@router.get("/api/logos")
async def ready_logos(request: Request, keys: str = ""):
    """Which of these logos can be shown now, and whether more are on their way. Starts fetching the missing ones."""
    require_user(request, onboarded=False)
    wanted = [k for k in dict.fromkeys(keys.split(",")) if k in SITES]
    ready = [k for k in wanted if _saved(k)]
    for key in wanted:
        if key not in ready and key not in _running and _failed.get(key, 0) <= time.monotonic():
            _start(key)
    return JSONResponse({"ready": ready, "more": any(k in _running for k in wanted)})


@router.get("/logos/{key}")
async def logo(request: Request, key: str):
    require_user(request, onboarded=False)
    path = _saved(key) if key in SITES else None
    if not path:
        raise HTTPException(404)
    # The picture comes from another site, so a drawing with a script in it must not be able to run it.
    return FileResponse(path, media_type=TYPES[path.suffix[1:]], headers={
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox", "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=604800"})
