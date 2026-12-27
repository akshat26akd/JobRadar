# JobRadar: context for AI assistants

Read this first, then `README.md` (features, limits, setup, file layout). This file holds what the README doesn't: decisions,
reasons, portal quirks and open items. Last updated 23 Dec 2026. Update it when something here changes.

## What it is

A local FastAPI + SQLite + Playwright app for one job seeker in India. The user presses **Run once**; it searches the portals
he ticked, filters and scores jobs against his resume with Gemini, writes application kits and finds people to contact. It then
stops.

It runs on his personal Windows laptop (Intel i5, 16 GB RAM, no usable GPU; Edge is the default browser) with a free Gemini
API key. It was first called "Job Hunt Agent", which is why names such as `JHA_PORT` and `jobhunt.db` remain. Keep them, or
existing installs lose their data.

## Working with this user

* He writes informal English. Reply briefly, in plain words, with clear steps.
* He can't pay for AI. Everything must work on the free Gemini API. His Google AI Pro plan does not cover the API.
* Ask before opening real job portals, using his Gemini key or installing packages. Never ask for keys or passwords in chat.
* Treat `data/` as private: it holds his resume, database and logged-in browser sessions. Never change it in tests; use a copy
  and delete the copy afterwards.
* If you use git, don't add Copilot or other AI co-author lines to commits or pull requests.

## Decisions he made (don't undo without asking)

* One run per button press. No timers, schedules or intervals anywhere.
* Job portals only, India only: LinkedIn, Naukri, Indeed India, Instahyre, Wellfound. Adzuna, Greenhouse and similar sources
  were removed on purpose.
* Use the computer's default browser; there is no browser setting.
* Portal buttons say **Connect**, then **Connected**. The login window opens in the centre and closes itself after login.
* Show the real best 15 per portal, not the first 15 found, and write 15 letters per run (defaults in `app/prefs.py`).
  `search_plan` makes up to 10 searches (first title in up to 5 cities, up to 4 other titles India-wide, one remote), and a portal
  gets about 10 result pages per run (`RESULT_PAGES`).
* Only jobs in his chosen cities, or remote. "India" in the city list is ignored when other cities are listed.
* Jobs seen in an earlier run say **Already listed**.
* Keep AI requests low by batching. He chooses the scoring and letter models on the **AI** page.
* Never apply, message or submit forms automatically.
* Contacts: hiring team first, then recruiter or HR, then anyone else at the company. Automatic for the best 5
  matches per run, plus a **Find contacts** button. He chose this over looking up every job, to protect his LinkedIn account.
* Letters and messages: friendly, more about his skills and fit, his account name, no percentages.
* The dashboard has an **All** tab and no activity list (that is now `/run-log`). AI settings live on the **AI** page only.
* Ask before stopping or restarting his running server.
* **Run once** doesn't start without a ticked portal and the ticked note about the sites' rules. Never tick that note for him.
* No web version for now (decided 23 Dec 2026). The portal search can't move to a server: it needs a logged-in Windows browser, and
  LinkedIn's rules forbid it for a public tool. If he asks again, the idea was a separate app with pasted jobs and permitted job
  sources, hosted with his GitHub student plan.

## How a run works

`agent.run_cycle` does these in order:

1. `portals.run` searches each portal. `agent.shortlist` ranks everything found by keywords, and the best 15 are opened and
   read. Up to 10 spares (`SPARE_JOBS`) replace jobs that turn out not to fit.
2. `matching.passes_filters` removes misfits, and `hide_duplicates` hides the same job found twice (`status='duplicate'`).
3. `matching.llm_score_batch` scores the best new jobs. Without a readable description a score can't go above 74
   (`TITLE_ONLY_MAX`).
4. `writer.build_kits` writes kits for jobs at or above the minimum score. A kit that is missing or names another job's company
   is replaced by a basic template.
5. `contacts.find_for_run` looks up people for the best open jobs without contacts (`jobs.contacts_json`).
6. `mailsync` reads Gmail, if turned on.

`writer.present` prepares stored kits for display: it fills in the contact's name and removes percentages, so older kits benefit
too.

If the AI is unavailable, unscored jobs keep `status='new'` and wait for the next run. If it answers but the answer is unusable
even after the fallback, those jobs get their keyword score instead.

## Gemini

* `app/models.py` is the one place for models: limits, ratings, spacing, thinking level and batch sizes. When you change it,
  also update the table in `README.md`.
* `llm.ask_json` returns `(data, model_used)`. If the chosen model is used up, busy, missing or returns bad JSON, it falls back
  to the base model (`JHA_GEMINI_MODEL`, default Flash Lite).
* A used-up daily limit is recognised by `PerDay` in the error's `quotaId`. The app counts the day in UTC-8 (`db.quota_day`),
  so in summer its count resets an hour after Google's.
* Limits belong to the Google project, not the key. A second key in the same project gives no extra requests.
* `app/privacy.py` removes name, email, phone and links before sending. Keep every new prompt behind it.
* Real use: before batching, 44 requests for 68 scored jobs and 20 letters. After it, 6 requests for 28 jobs and 10 letters.

## Portal quirks (`app/sources/portals.py`)

These break when a site changes its pages. If a portal finds 0 jobs, start here.

| Portal | Notes |
|---|---|
| LinkedIn | Result cards are found by `[componentkey^="job-card-component-ref-"]` |
| LinkedIn contacts (`app/contacts.py`) | Searching people by company name returns the wrong people. So: company search, exact name match (an Indian office wins over a namesake), then `/company/<name>/people/`. Class names there are random, so a person's card is the largest block linking to one `/in/` profile. Too many requests give HTTP 429 |
| Indeed | Uses `in.indeed.com`. Full text needs a login; it is in `#jobDescriptionText` or `.simple-job-description-html` |
| Naukri | Works without a login |
| Instahyre | Search uses the site's own data address. The description comes from the public job page, fetched without cookies (`credentials: 'omit'`), because an unfinished Instahyre profile gets redirected |
| Wellfound | Login is recognised by the `rl_user_id` cookie |

`app/browser.py`: searching happens in a window placed off-screen at -2400,-2400. During **Connect** the app only reads which
cookies exist, never passwords. A browser profile can be open in only one window at a time.

## Changing and testing

* Windows only. Keep PowerShell commands compatible with version 5.1. Source files use CRLF line endings.
* There is no test suite. Earlier changes were tested with temporary scripts, deleted afterwards. To repeat that:
  1. Set `JHA_DATA_DIR` to a new temporary folder and `JHA_PORT` to a free port **before** importing `app`.
  2. Replace the portal searches and the Gemini HTTP calls with fakes. Include busy, used-up and bad-JSON answers.
  3. Check pages with Playwright in light, dark and phone sizes.
* Run the app with `start.bat`, or `python run.py` in a prepared environment.
* Changes to templates, CSS and JavaScript show at once in a running app. Changes to Python files need a restart.
* Saved keys are encrypted for one Windows user on one computer, so they can't be read after `data/` is copied elsewhere.

## Not yet confirmed

* Instahyre descriptions: the final reading code has not been run on the live site.
* The current letter prompt has been tested only with simulated answers. Ask him how real letters read, and whether letters written
  in one request sound alike. If they do, lower `letter_batch` in `app/models.py`.
* The LinkedIn job poster (`.message-the-recruiter` on the public job page): tested only with a made-up page, because none of 7
  real posts checked named one. The rest of the contact lookup worked on the live site for one company.
