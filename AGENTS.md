# JobRadar: context for AI assistants

Read this first, then `README.md` (features, limits, setup, file layout). This file holds what the README doesn't: decisions,
reasons, portal quirks and open items. Last updated 30 Dec 2026. Update it when something here changes.

## What it is

A local FastAPI + SQLite + Playwright app for one job seeker in India. The user presses **Run once**; it searches the portals
he ticked, filters and scores jobs against his resume with Gemini, finds people to contact and writes LinkedIn messages. It then
stops.

It runs on his personal Windows laptop (Intel i5, 16 GB RAM, no usable GPU; Edge is the default browser) with a free Gemini
API key. It had another name at first. On 27 Dec 2026 he asked to remove it everywhere. The only trace is in `app/core/db.py`, which renames
the old `jobhunt.db` once; keep that, or installs that weren't updated yet lose their data.

## Working with this user

* He writes informal English. Reply briefly, in plain words, with clear steps.
* He can't pay for AI now. Everything must work on the free Gemini API; OpenRouter, Groq, DeepSeek, ChatGPT and Claude are optional (30 Dec 2026, his request). His Google AI Pro plan does not cover the API.
* Ask before opening real job portals, using his Gemini key or installing packages. Never ask for keys or passwords in chat.
* Treat `data/` as private: it holds his resume, database and logged-in browser sessions. Never change it in tests; use a copy
  and delete the copy afterwards.
* If you use git, don't add Copilot or other AI co-author lines to commits or pull requests.

## Decisions he made (don't undo without asking)

* One run per button press. No timers, schedules or intervals anywhere.
* India only. Job portals: LinkedIn, Naukri, Indeed India, Instahyre, Wellfound. Adzuna and similar sources were removed on
  purpose. On 27 Dec 2026 he asked for famous companies' own career sites, so `app/search/companies/` was added. Some of them use Greenhouse;
  that is fine. The same day he asked for the list to grow after each run (`finder.py`, setting `auto_companies`).
* Use the computer's default browser; there is no browser setting.
* Portal buttons say **Connect**, then **Connected**. The login window opens in the centre and closes itself after login.
* Show the real best 15 per portal, not the first 15 found (default in `app/core/prefs.py`).
  LinkedIn gets twice that (`portals.DOUBLE`, 30 Dec 2026), as the company sites do.
  `search_plan` makes up to 11 searches (first title in up to 5 cities, up to 5 other titles India-wide, one remote), and a portal
  gets about 10 result pages per run (`RESULT_PAGES`).
* Only jobs in his chosen cities, or remote. "India" in the city list is ignored when other cities are listed.
* Jobs seen in an earlier run say **Already listed**.
* Keep AI requests low by batching. He chooses the scoring and letter models in **Settings → AI**.
* Never apply, message or submit forms automatically.
* Contacts: hiring team first, then recruiter or HR, then anyone else at the company. Automatic for all
  jobs to review, best first, plus a **Find contacts** button (27 Dec 2026; it was the best 5 per run). `MAX_LOOKUPS_PER_DAY` (15)
  still protects his LinkedIn account, so the others wait for the next days. Ask before raising it.
* A run writes only LinkedIn messages, and only for jobs with a contact. Cover letters and emails are written when he presses the
  button, to save tokens (decided 27 Dec 2026).
* Letters and messages: friendly, more about his skills and fit, his account name, no percentages.
* Colourful look with a light and dark theme slider (`shared/theme.html`, 27 Dec 2026). Colours are defined once, as `light-dark()` variables at the top of
  `style.css`; the slider sets `data-theme` on the page. Icons are in `static/icons.svg`, drawings in `dashboard/hero_art.html` and
  `shared/empty_art.html`.
* Real logos (27 Dec 2026, `app/web/logos.py`, macros in `shared/logos.html`). They are fetched from each site into `data/logos` and never
  committed, because they are other companies' trademarks. Only addresses in that file are used, and each logo was checked by eye: do the
  same before adding one, since a wrong logo is worse than a letter. All were checked again on 30 Dec 2026; 24 come from Google's icon service (`FROM_GOOGLE`),
  because those companies' own sites refuse, and State Street has none. Dropdowns can't show pictures, so the AI choice shows the logo beside its label. Many sites refuse a request without an `Accept` header.
* All settings stay visible on one page: no tabs or folded sections. Only the list of companies is folded (30 Dec 2026); its logos
  are fetched when he opens it.
  Settings save by themselves: a form with `data-autosave` is sent by
  `app.js` with an `X-Autosave` header, and its route answers with `saved(...)` from `app/web/common.py`. Passwords are sent only when finished,
  and the API key, resume, password change, clear job data and delete account keep their buttons.
* The dashboard motivates with facts only: weekly goal, applications per day, the best open job and a short celebration. No invented
  numbers or pressure.
* **Top 25** tab (30 Dec 2026, `top_of_each` in `app/web/dashboard.py`): the portals take turns, so each gives about 5 jobs; others fill the
  places a portal leaves free. Only scores from `TOP_TAB_SCORE` (75). `matching.nearly_same_job` hides copies with a slightly different title.
* Smaller review list (30 Dec 2026): after each run, jobs from earlier runs scoring below `clear_below` (85) get `status='cleared'`
  (`agent.clear_older`). They aren't deleted, because a deleted job would be found, scored and marked New again. New jobs stay until the next
  run. Jobs with `kept=1` (restored, or a letter written by button) or notes stay too.
* **New** tab, and a dropdown instead of the tabs on phones (30 Dec 2026). New means `db.REVIEW_RUN`: the run that put the job on the review
  list. That can be later than `first_run`, because some jobs are only scored in a later run.
* **Clear job data** (30 Dec 2026, `/settings/clear-jobs`) always has a second page to confirm, and keeps applications unless he ticks them.
  `contacts.deleting_jobs` makes sure this doesn't give back the day's LinkedIn lookups.
* The dashboard has an **All** tab and no activity list (that is now `/run-log`). AI settings are a section of Settings, with no
  tab of their own (27 Dec 2026).
* Ask before stopping or restarting his running server.
* **Run once** doesn't start without a ticked portal and the ticked note about the sites' rules. Never tick that note for him.
* No web version for now (decided 23 Dec 2026). The portal search can't move to a server: it needs a logged-in Windows browser, and
  LinkedIn's rules forbid it for a public tool. If he asks again, the idea was a separate app with pasted jobs and permitted job
  sources, hosted with his GitHub student plan.

## Structure

Folders by feature since 27 Dec 2026, at his request. `core` is used by everything and only reaches up for the model names in `ai`; `search/agent.py`
is the only file in `search` that calls `outreach`; the pages in `web` call it too. In `web`, each file has its own `router`, shared helpers are in `common.py`, and
templates are in folders with the same names. Keep new code in the folder of its feature.

## How a run works

`agent.run_cycle` does these in order:

1. `portals.run` searches each portal, while `companies.run` searches the company sites at the same time. `agent.shortlist` ranks everything found by keywords, and the best 15 are opened and
   read. Up to 10 spares (`SPARE_JOBS`) replace jobs that turn out not to fit. A block or two failed searches in a row end that
   portal's search without opening jobs, but everything found is saved, also when he presses Stop.
2. `matching.passes_filters` removes misfits, and `hide_duplicates` hides the same job found twice (`status='duplicate'`).
3. `matching.llm_score_batch` scores the best new jobs. Without a readable description a score can't go above 74
   (`TITLE_ONLY_MAX`). Then `clear_older` takes older jobs with a modest score off the review list, if the run found any jobs.
4. `contacts.find_for_run` looks up people for all jobs to review without contacts (`jobs.contacts_json`).
5. `agent.write(writer.MESSAGES, ...)` writes LinkedIn messages for jobs with someone to message, except those without a readable
   description. Only the kinds those contacts need are written. The buttons use the same function, with `writer.LETTER` for the cover
   letter and email. An answer that is missing or names another job's company is replaced by a basic template.
6. `mailsync` reads Gmail, if turned on.
7. `finder.find_more` checks more employers for the company sites, if turned on.

Both halves are kept in `jobs.kit_json`; either can be missing. `writer.present` prepares them for display: it fills in the contact's name and removes percentages, so older kits benefit
too.

If the AI is unavailable, unscored jobs keep `status='new'` and wait for the next run. If it answers but the answer is unusable
even after the fallback, those jobs get their keyword score instead.

`matching.title_matches` knows the usual spellings of DevOps and SRE, and reads a title such as "Site Reliability Engineer (SRE)" as two names. Before
30 Dec 2026 that title rejected every SRE job. A job LinkedIn recommends may have any title if its description names `ENOUGH_SKILLS` of his skills
(`text_decides`); until it has been read it isn't saved, so the next run looks at it again.

## Gemini

* `app/ai/models.py` is the one place for models: limits, spacing, thinking level and batch sizes. When you change it, also update the
  table in `README.md`, the only place with the ratings. He wants the model choice in Settings short: two dropdowns (30 Dec 2026).
* `app/ai/providers.py` holds what differs between the AI companies. OpenRouter, Groq and DeepSeek share `ChatCompletions`; another company of that kind needs only a
  small class there, its pace in `models.PACE` and a logo. OpenRouter shows only its free models, because it lists about 490. A model's id says whose it is (`openai:...`, `anthropic:...`, otherwise
  Gemini), so scoring and writing can use different companies. Each key has its own secret and stays saved. Lists of models are kept in the `ai_models` table.
  `BY_AI` (`"gemini"`) marks a text written by any AI. All except Gemini were tested only with simulated answers.
* `llm.ask_json` returns `(data, model_used)`. If the chosen model is used up, busy, missing or returns bad JSON, it falls back
  to the base model (`JOBRADAR_GEMINI_MODEL`, default Flash Lite).
* A used-up daily limit is recognised by `PerDay` in the error's `quotaId`. The app counts the day in UTC-8 (`db.quota_day`),
  so in summer its count resets an hour after Google's.
* Limits belong to the Google project, not the key. A second key in the same project gives no extra requests.
* `app/core/privacy.py` removes name, email, phone and links before sending. Keep every new prompt behind it.
* `matching.brief` shortens job posts before sending (1,600 characters for scoring, 1,200 for messages, 3,000 for
  letters). It keeps requirements and
  drops company introductions, benefits and legal notes. Tested on made-up posts only.
* The run log's last line shows tokens per run, as reported by each AI company.
* Real use: before batching, 44 requests for 68 scored jobs and 20 letters. After it, 6 requests for 28 jobs and 10 letters.

## Portal quirks (`app/search/portals.py`)

These break when a site changes its pages. If a portal finds 0 jobs, start here.

| Portal | Notes |
|---|---|
| LinkedIn | Result cards are found by `[componentkey^="job-card-component-ref-"]`. For signed-in users it ignores a city's name in the address and searches near their home, so every city search returned the same jobs; only its own number works (`geoId`, `LINKEDIN_PLACES`; checked live 30 Dec 2026). `linkedin_for_you` reads the two lists on the user's Jobs page (`origin=..._LANDING` links) first and marks those jobs `recommended`. Its search is by meaning, so other titles bring few new jobs |
| LinkedIn contacts (`app/outreach/contacts.py`) | Searching people by company name returns the wrong people. So: company search, exact name match (an Indian office wins over a namesake), then `/company/<name>/people/`. Class names there are random, so a person's card is the largest block linking to one `/in/` profile. Too many requests give HTTP 429 |
| Indeed | Uses `in.indeed.com`. Full text needs a login; it is in `#jobDescriptionText` or `.simple-job-description-html` |
| Naukri | Works without a login |
| Instahyre | Search uses the site's own data address. The description comes from the public job page, fetched without cookies (`credentials: 'omit'`), because an unfinished Instahyre profile gets redirected |
| Wellfound | Login is recognised by the `rl_user_id` cookie |

Company sites (`app/search/companies/`: `listing.py` the companies, `systems.py` one row of `LIST` and `READ` per job system, `search.py`
one search, `finder.py` new companies):

* The source is called `companies` in the database and has no `login_url` in `browser.PLATFORMS`. Use `browser.LOGIN_PLATFORMS` where a
  login matters.
* Workday refuses with HTTP 429 after about 50 requests in a short time, for all its companies together and for several minutes. Going
  slower doesn't help, so 10 companies take turns per run (16 left no requests for reading) (`company_sites` table). Test with fakes; repeated live runs get blocked.
* Workday ignores a filter it doesn't know and then returns jobs from every country, so `workday_filter` reads the site's real one.
* Google asks programs not to open result pages after the first. Meta and Goldman Sachs forbid automated reading: don't add them.
* Before adding a company, check who the address belongs to, because the names in Oracle and Workday addresses are often unclear.
* General titles (27 Dec 2026): on company sites, and on LinkedIn since 30 Dec 2026, `matching.general_title` accepts titles such as "SDE II" and the description must
  name `ENOUGH_SKILLS` of his skills. In a live test this raised the matches from 15 to 28. Read jobs that don't fit are saved as
  filtered, so they aren't opened again.
* Up to 30 of its jobs are scored per run instead of 15, because it stands for more than a hundred sites.
* If the portal search or the company search crashes, the other one and the scoring go on (`agent.run_cycle`).
* `finder.py` adds at most `MOST_ADDED` (150) companies. It guesses an address from the company's name on Greenhouse, Lever, Ashby and SmartRecruiters only, and confirms that the page
  belongs to that company. In a check of about 200 names on 27 Dec 2026, 39 qualified and are now in `listing.py`. Most Indian start-ups
  use systems without a readable page. Workable and BambooHR were tried and refused or gave nothing useful.
* Jobs that weren't read aren't saved, so the next run finds them again.

`app/search/browser.py`: searching happens in a window placed off-screen at -2400,-2400. During **Connect** the app only reads which
cookies exist, never passwords. A browser profile can be open in only one window at a time.

## Changing and testing

* Windows only. Keep PowerShell commands compatible with version 5.1. Files are stored with LF line endings.
* There is no test suite. Earlier changes were tested with temporary scripts, deleted afterwards. To repeat that:
  1. Set `JOBRADAR_DATA_DIR` to a new temporary folder and `JOBRADAR_PORT` to a free port **before** importing `app`.
  2. Replace the portal searches and the Gemini HTTP calls with fakes. Include busy, used-up and bad-JSON answers.
  3. Check pages with Playwright in light, dark and phone sizes.
* Run the app with `start.bat`, or `python run.py` in a prepared environment.
* Changes to templates, CSS and JavaScript show at once in a running app. Changes to Python files need a restart.
* Saved keys are encrypted for one Windows user on one computer, so they can't be read after `data/` is copied elsewhere.

## Not yet confirmed

* He got 0 jobs to review on his other laptop with the version of 27 Dec 2026 (`fd2ef83`). The cause isn't known; ask for the run log.
* Company sites: on 27 Dec 2026 Microsoft refused with HTTP 429 in most test runs and answered in the last one, so it is searched last
  in its group. The limit of 10 Workday companies per run is an estimate. The app and its pages were run only on a
  small stand-in for FastAPI, because the packages couldn't be installed on that computer.
* Instahyre descriptions: the final reading code has not been run on the live site.
* The current letter prompt has been tested only with simulated answers. Ask him how real letters read, and whether messages
  written in one request sound alike. If they do, lower `message_batch` in `app/ai/models.py`.
* The LinkedIn job poster (`.message-the-recruiter` on the public job page): tested only with a made-up page, because none of 7
  real posts checked named one. The rest of the contact lookup worked on the live site for one company.
