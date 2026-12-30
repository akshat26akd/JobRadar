# JobRadar

A personal job-hunting app that runs **on your own Windows computer**. Press **Run once** and it searches your job portals
and the career sites of more than 200 well-known companies for jobs in India, scores them against your resume, finds people to
contact and writes your LinkedIn messages. Then it stops. Cover letters and emails are written when you ask for them.
You do the applying.

The AI is **Google Gemini**, used with your own free API key. A Google AI Pro subscription isn't needed and doesn't raise the limits.
OpenRouter, Groq, DeepSeek, ChatGPT and Claude can be used too. They are optional.

## Quick start

1. Install [Python 3.11 or newer](https://www.python.org/downloads/) and tick **Add Python to PATH**.
2. Double-click **`start.bat`**. The first start installs what it needs, then opens <http://127.0.0.1:8765>.
3. **Register** with your name, email and password. They stay on this computer.
4. **Connect Gemini**: create a key in [Google AI Studio](https://aistudio.google.com/api-keys) with a new project, leave billing
   off, and paste the key into the app.
5. **Upload your resume** (PDF, DOCX or TXT), check your profile, and set your job titles, cities and work mode.
6. On the dashboard, click **Connect** next to each portal and log in. The window closes by itself.
7. In **Settings → Job portals**, tick the portals and **Company sites** to search, then read and
   tick the note about their rules. Settings save by themselves.
8. Press **▶ Run once**.

## Everyday use

1. Start `start.bat` and press **Run once**. There is no timer; it searches only when you press it.
2. Look through **Your best matches**. **All** shows the 30 best open jobs from every portal, and each portal has its own tab.
   **New** shows the jobs that the latest run added to your list.
   **Top 25** shows the best jobs of every portal together, about 5 from each, with a score of at least 75 and each job only once.
   Jobs are marked **New** or **Already listed**. On a phone, a dropdown replaces the tabs.
   Older jobs scoring below 85 leave the list after each run. They stay under **Jobs → Cleared**, where **Restore** brings one back for good.
3. Open **Who to contact** and the LinkedIn messages. If you need a cover letter or email, press **Write cover letter and email** on
   that job. Read everything before you send it. If the AI gets a text wrong, that job gets a basic template instead.
4. Press **Apply**, then **Mark as applied**. **This week** on the dashboard counts your applications against your weekly goal.

The slider at the top switches between the light and dark theme.

Portals and well-known companies show their real logos. JobRadar gets each logo once from the company's own site, or from
Google's icon service if that site has none, and keeps it in `data/logos`. Other companies show a coloured letter. Logos belong to their owners.

| Where | What you can change |
|---|---|
| Settings → AI | Keys for Gemini and the other AIs, models, minimum score, the score below which older jobs are cleared (0 turns it off), LinkedIn messages on or off, daily request limit |
| Settings → Job preferences | Job titles, cities, work mode, salary, notice period, filters, weekly goal |
| Settings → Job portals | Portals to search, jobs to read per portal (15), automatic contacts and new companies on or off |
| Settings → Resume, Profile | Resume, skills, achievements |
| Settings → Gmail updates | Moves applications to Interview, Offer or Rejected based on your email (optional) |
| Settings → Account | Name (signs your letters), photo, password, clear job data, delete account |

| Problem | What to do |
|---|---|
| **Run once** opens Settings | No portal is ticked, or the note about their rules isn't. Turn them on and run again |
| A portal is no longer connected | Click **Connect** and log in again |
| A portal finds 0 jobs | Open the **Run log** on the dashboard. The site may want a login or captcha, or may have changed its pages, which needs a fix in `app/search/portals.py` |
| "Stopped at search 3 of 10" in the run log | The portal asked for a login or failed twice in a row. The jobs found before that are kept, and the unread ones are opened in the next run |
| "Company sites that couldn't be read" in the run log | Normal for a few of them. They are tried again in the next run. If the same company fails every time, its site has changed, which needs a fix in `app/search/companies/systems.py` |
| Nothing to review after a run | The dashboard lists what happened to the jobs, such as other cities or a score below your minimum. Change that setting, then use **Check old jobs again** |
| "AI scoring paused" in the run log | A limit was reached or the AI is unavailable. Run again later; the waiting jobs are kept |
| "LinkedIn is limiting requests" | Wait a day before looking up more contacts |

**Updating:** close JobRadar, delete the old `app` folder, put the new files in its place and keep `data`. After the update of
27 Dec 2026 the database is called `jobradar.db`; the app renames it by itself on the first start.

**Moving to another computer:** copy the folder without `.venv`. If you bring `data`, enter your AI keys and Gmail app password
again and reconnect the portals, because Windows encrypts them for one computer only.

**Starting fresh:** **Settings → Account → Clear job data** deletes all found jobs with their scores, contacts, messages, letters and notes, and
the run log. A second page asks you to confirm. Applications are kept unless you tick them too. Your account, resume, settings and
portal logins stay. The next run may find some of the same jobs and score them again.

**Saving the code on GitHub:** use a **private** repository. Before each commit, run `git status` and make sure `data/` isn't listed.

## What happens in each run

| Step | Details | AI requests |
|---|---|---|
| Search | Your first job title in up to 5 cities, up to 5 other titles across India, and remote jobs. On LinkedIn also the two lists on your own Jobs page: based on your preferences, and matching your profile | none |
| Filter | Job title, city, work mode, posting age, experience, and the words and companies you skip | none |
| Read | Everything found is compared, and the best 15 per portal (30 on LinkedIn) are opened and read. Up to 10 more replace ones that don't fit | none |
| Duplicates | The same job on several portals is shown once, with links to the others | none |
| Score | New jobs get 0-100 with a reason and missing skills, 12 per request | up to 10 with everything ticked |
| Clear old jobs | Jobs from earlier runs scoring below 85 leave your review list, unless you restored them, made notes or wrote a letter for them | none |
| Contacts | People to contact for all jobs to review, best first, up to 15 lookups a day. The others follow on the next days | none |
| LinkedIn messages | Invitation and message for each job with a contact, up to 10 jobs per request | 1 or 2 |
| Gmail (optional) | Reads recent emails and updates your applications | none |
| More companies | Checks up to 20 more employers and adds the good ones to the company sites | none |

A scored job isn't scored again unless its full description is read for the first time later. A job whose description couldn't be
read gets no automatic messages; its page can still write them.

**Write cover letter and email** on a job uses 1 request. It also writes screening answers, resume tips and interview prep.

To save tokens, the AI gets only the useful part of each job post: requirements and duties first, without the company introduction,
benefits and legal notes. The last line of each run in the **Run log** shows the AI requests and tokens used.

## Job portals

| Portal | Without login | With login |
|---|---|---|
| LinkedIn | Search and full descriptions | Also contacts, and the two job lists on your own Jobs page |
| Naukri | Search and full descriptions | Same |
| Indeed India | Search and short summary | Full descriptions |
| Instahyre | Search and full descriptions | Same |
| Wellfound | Search and full descriptions | Same |

* **Connect** opens Chrome, Edge or Brave with a separate profile, so logging in to your normal browser doesn't count. JobRadar
  only checks which login cookies exist and never sees your password.
* Searching happens in a hidden window with pauses between pages. It is **read-only**: it never applies, messages or edits anything.
* **These sites don't allow automated searching and could limit or block your account.** Keep to about one run a day. If a portal
  shows a captcha or warning, leave it off for a few days.

## Company sites

Tick **Company sites** to also search companies' own career pages, such as Amazon, Google, Microsoft, Apple, NVIDIA, Adobe, Airbnb,
Stripe, JPMorganChase, Walmart, Razorpay, Meesho and Swiggy. **Settings → Job portals** shows the full list.

* They need no login, so no account can be limited. JobRadar sends them only your job titles and, to find new ones, employers' names.
* They are searched while the portals are searched, for your first 3 job titles (2 on Workday). Up to 60 promising jobs are read, spread over the
  companies, and the best 30 are scored.
* Many companies post every engineering job as **SDE** or **Software Engineer**. If your job titles are engineering ones, up to 60 more
  jobs with such a general title are opened, plus those that arrive with their text. They are kept only if they name at least 3 skills
  from your profile, so keep your skills up to date.
* About 60 companies, such as NVIDIA, Cisco and Visa, share a system called Workday that allows few searches. 10 of them take a turn
  in each run, so all are covered in about 7 runs.
* **The list grows by itself.** After each run that includes the company sites, up to 20 employers are checked, starting with those behind
  your best matches on the portals. One is added if it has a public job page that can be read and either a suitable job or at least 3 jobs in India.
  New ones are named in the run log and in Settings, where you can turn this off. At most 150 are added. Employers on other systems can't be added this way.
* To leave a company out, add it to the companies to skip in **Settings → Job preferences**.
* Not included: Meta and Goldman Sachs, whose sites forbid automated reading, and Uber, Atlassian, Booking.com, AMD, Flipkart, PhonePe and
  Spotify, whose listings couldn't be read when checked on 27 Dec 2026.

## Who to contact

Up to 3 people per job, best first:

1. **Hiring team**: an email address in the job post or, for LinkedIn jobs, the person who posted it. Many posts name nobody.
2. **Recruiter or HR** at the company.
3. **Works there**: someone in the same field if possible, with a message asking for a referral.

* **Find contacts** does this for any other job. Each lookup opens up to 3 LinkedIn pages, and JobRadar stops at 15 lookups a day
  to protect your account.
* The company name must match exactly, otherwise nobody is suggested. Use **Check the company on LinkedIn** to be sure.
* If the job post gives an email address, it is shown next to the email and filled in when you open Gmail. Most posts don't give one,
  and JobRadar never guesses an address.
* Messages greet the contact by name. The invitation fits the 200 characters LinkedIn allows on free accounts.

## AI models and limits

Choose one model to score jobs and one to write messages and letters in **Settings → AI**. They can be from different companies, for example
free Gemini to score and Claude to write. Every key stays saved, so you can switch at any time. The lists of the other AIs' models come from
the companies themselves and are updated when you save a key and at the start of each run that uses them.

| Other AI | Cost, as of 30 Dec 2026 | Good to know |
|---|---|---|
| [OpenRouter](https://openrouter.ai/settings/keys) | Free models, 50 requests a day, or 1,000 after buying $10 of credit | Only its free models are shown. They change often |
| [Groq](https://console.groq.com/keys) | Small free plan, about 100 requests and 200,000 tokens a day | Gets 8 jobs per request and is asked every 30 seconds, because of its limit per minute |
| [DeepSeek](https://platform.deepseek.com/api_keys) | Paid by use, about $0.15 to $1.20 per million tokens for its Flash model | Needs a balance |
| [ChatGPT](https://platform.openai.com/api-keys), [Claude](https://platform.claude.com/keys/api-keys) | Paid by use | A ChatGPT Plus or Claude Pro subscription doesn't cover it |

For the paid ones, set a spending limit on their website. If a chosen model fails, is used up or has no credit left,
Gemini 3.5 Flash Lite takes over, as long as a Gemini key is saved. The free limits below are for Gemini.

| Model | Intelligence rating | Office work rating | Starts answering in | Free requests a day |
|---|---|---|---|---|
| Gemini 3.5 Flash Lite (default for scoring) | not rated | 1000 | about 4 s | 500 |
| Gemini Helium (default for letters) | 55 | not rated | about 26 s | 20 |
| Gemini 4 Hydrogen | 50 | not rated | about 38 s | 20 |
| Gemini 3.8 Flash | not rated | 1453 | about 16 s | 20 |

* **Ratings** are from Artificial Analysis, checked on 23 Dec 2026. The two use different scales, so don't compare one with the
  other. Neither measures cover letters.
* **Free limits** were read on 22 Dec 2026 and reset at about 1:30 PM in India (12:30 PM in summer). Google can change them. Check
  yours on the [rate limit page](https://aistudio.google.com/rate-limit); if they differ, update `app/ai/models.py`.
* If a model is used up or busy, Flash Lite takes over. If that is unavailable too, the rest waits for the next run.
* Stay with one scoring model: each one marks differently, so changing it can change which jobs pass your minimum score.
* Without an AI key, jobs are scored by keywords and messages and letters are basic templates.

## Privacy and security

* The app is only reachable from this computer. Your data is in the `data` folder; never share it or upload it.
* Your AI keys and Gmail app password are encrypted by Windows.
* To get logos, JobRadar visits the start pages of the portals and companies shown on the page. For 24 companies it asks Google's icon
  service instead. It sends nothing about you.
* Your name, email, phone number and links are removed before anything goes to an AI, and contacts' names are never sent. Your
  work history, skills, education and location **are** sent. On Gemini's free plan Google may use them to improve its products, people
  may review them, and Google asks you not to submit personal information. **Settings → AI** says what applies to the other AIs.

## Project layout

```
start.bat            starts the app (installs what it needs the first time)
run.py               starts the local server and opens the browser
app/main.py          puts the app together
app/core/            settings, database, encryption, removing personal details
app/ai/              Gemini and the other AIs: models and limits, connection
app/candidate/       resume and profile
app/search/          one run (agent.py), the five portals, browser, filters and scores
app/search/companies/  company career sites: the list, how to read them, finding more
app/outreach/        contacts, messages and letters, Gmail updates
app/web/             the pages: one file per area, templates in the same groups, styles and icons
data/                your database, resume and portal logins (never uploaded)
AGENTS.md            notes for AI assistants
```

`JOBRADAR_PORT`, `JOBRADAR_DATA_DIR` and `JOBRADAR_GEMINI_MODEL` change the port, data folder and base model.
