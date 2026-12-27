"""The companies whose own career sites are searched."""
from dataclasses import dataclass

SOURCE = "companies"  # its name in the database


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
    # Microsoft is last because it often refuses, and two refusals in a row end the turn of the whole system.
    *_all("eightfold", """
        Qualcomm = careers.qualcomm.com qualcomm.com;
        Ericsson = jobs.ericsson.com ericsson.com; Infineon Technologies = jobs.infineon.com infineon.com;
        Lam Research = careers.lamresearch.com lamresearch.com; Vodafone = jobs.vodafone.com vodafone.com;
        Applied Materials = careers.appliedmaterials.com appliedmaterials.com; Dolby = jobs.dolby.com dolby.com;
        Eaton = eaton.eightfold.ai eaton.com; Microsoft = apply.careers.microsoft.com microsoft.com"""),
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
        Canonical = canonical; 6sense = 6sense; Anaplan = anaplan; Appian = appian; BitGo = bitgo; Contentstack = contentstack;
        Conviva = conviva; Coupang = coupang; FalconX = falconx; FourKites = fourkites; Glance = glance; HighRadius = highradius;
        LogicMonitor = logicmonitor; Neo4j = neo4j; Observe.AI = observeai; Payoneer = payoneer; project44 = project44; Quince = quince;
        Simpplr = simpplr; Smartsheet = smartsheet; Truecaller = truecaller; Turing = turing; Zenoti = zenoti; Zeta Global = zetaglobal"""),
    *_all("lever", """
        CRED = cred; Meesho = meesho; Paytm = paytm; Zeta = zeta; FamPay = fampay; Mindtickle = mindtickle; Hevo Data = hevodata;
        Nium = nium; Coupa Software = coupa; Veeva Systems = veeva; Acceldata = acceldata; Bazaarvoice = bazaarvoice; Outreach = outreach; Saviynt = saviynt"""),
    *_all("ashby", """
        OpenAI = openai; Notion = notion; Snowflake = snowflake; Harvey = harvey; Sarvam AI = sarvam; ElevenLabs = elevenlabs;
        Atlan = atlan; Zapier = zapier; Airwallex = airwallex; UiPath = uipath; ClickHouse = clickhouse; CloudBees = cloudbees; Gainsight = gainsight; Kong = kong;
        OpenGov = opengov; Poshmark = poshmark; ServiceTitan = servicetitan; Sophos = sophos; SpotDraft = spotdraft;
        SurveyMonkey = surveymonkey; Tekion = tekion"""),
    *_all("smartrecruiters", """
        Bosch = BoschGroup; Swiggy = Swiggy; Freshworks = Freshworks; Nagarro = Nagarro1; Experian = Experian;
        NielsenIQ = NielsenIQ; AbbVie = AbbVie; Western Digital = WesternDigital; Continental = Continental; Ubisoft = Ubisoft2;
        Grab = grab; Wise = wise"""),
]
