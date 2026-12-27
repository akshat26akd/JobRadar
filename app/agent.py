"""Per-user background agent. Each run goes once through: search -> filter -> score -> prepare kits -> sync email."""
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from . import browser, contacts, db, llm, mailsync, matching, models, writer
from .sources import portals
from .prefs import with_defaults

log = logging.getLogger("jha.agent")


class AgentState:
    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.phase = "stopped"
        self.step = 0  # 1 search, 2 score, 3 write, 4 finish
        self.cycles = 0
        self.last_cycle_at: str | None = None
        self.started_at: str | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def as_dict(self) -> dict[str, Any]:
        return {"running": self.running, "phase": self.phase if self.running else "stopped", "step": self.step if self.running else 0,
                "cycles": self.cycles,
                "last_cycle_at": self.last_cycle_at, "started_at": self.started_at if self.running else None}


_states: dict[int, AgentState] = {}


def state(user_id: int) -> AgentState:
    if user_id not in _states:
        _states[user_id] = AgentState()
    return _states[user_id]


def start(user_id: int) -> None:
    st = state(user_id)
    if st.running:
        return
    st.started_at = db.now()
    st.step, st.phase = 1, "Starting"
    st.task = asyncio.create_task(_run(user_id), name=f"agent-{user_id}")
    db.log_event(user_id, "Run started")


async def stop(user_id: int) -> None:
    st = state(user_id)
    if st.running:
        st.task.cancel()
        try:
            await st.task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        db.log_event(user_id, "Agent stopped")
    st.phase = "stopped"


async def stop_all() -> None:
    for uid in list(_states):
        await stop(uid)


async def _run(user_id: int) -> None:
    try:
        await run_cycle(user_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.exception("run failed")
        db.log_event(user_id, f"Run failed: {type(exc).__name__}: {exc}", "error")


async def run_cycle(user_id: int) -> dict[str, int]:
    st = state(user_id)
    row = db.get_profile_row(user_id)
    profile, prefs = row["profile"], with_defaults(row["prefs"])
    emit = lambda msg, level="info": db.log_event(user_id, msg, level)  # noqa: E731
    run_no = row["run_no"] + 1
    top = int(prefs.get("portal_top_jobs") or 15)
    ai_before = db.llm_calls_today(user_id)
    stats = {"fetched": 0, "new": 0, "again": 0, "filtered": 0, "scored": 0, "matched": 0, "kits": 0}

    def save(jobs: list[dict]) -> None:
        now = db.now()
        stats["fetched"] += len(jobs)
        with db.transaction():
            if jobs:
                db.execute("UPDATE profiles SET run_no=? WHERE user_id=?", (run_no, user_id))
            for job in jobs:
                inserted = db.insert_returning_new(
                    "INSERT OR IGNORE INTO jobs (user_id, source, external_id, company, title, location, remote, url, "
                    "apply_url, description, posted_at, salary, found_at, status, updated_at, first_run, last_run) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?, ?)",
                    (user_id, job["source"], job["external_id"], job["company"], job["title"], job["location"],
                     int(bool(job["remote"])), job["url"], job["apply_url"], job["description"], job["posted_at"],
                     job["salary"], now, now, run_no, run_no))
                if inserted:
                    stats["new"] += 1
                    continue
                key = (user_id, job["source"], job["external_id"])
                stats["again"] += db.execute(
                    "UPDATE jobs SET last_run=?, seen_count=seen_count+1 WHERE user_id=? AND source=? "
                    "AND external_id=? AND COALESCE(last_run, 0) < ?", (run_no, *key, run_no))
                if len(job["description"]) >= portals.FULL_TEXT_CHARS:
                    # Read in full for the first time: filter and score it again.
                    db.execute("UPDATE jobs SET description=?, posted_at=COALESCE(posted_at, ?), location=?, status='new', "
                               "heuristic_score=NULL, score=NULL, score_reason=NULL WHERE user_id=? AND source=? AND "
                               f"external_id=? AND {portals.UNREAD}",
                               (job["description"], job["posted_at"], job["location"], *key))

    def progress(text: str) -> None:
        st.phase = text

    def shortlist(jobs: list[dict]) -> list[dict]:
        """The most promising jobs to open and read: they pass the filters and aren't listed under another id."""
        listed: dict = {}
        for j in db.query("SELECT source, external_id, company, title, location FROM jobs WHERE user_id=? "
                          "AND status NOT IN ('filtered','duplicate')", (user_id,)):
            listed.setdefault(matching.job_key(j), []).append(j)
        picked: list[dict] = []
        good = [j for j in jobs if matching.passes_filters(j, prefs, profile)[0]]
        for job in sorted(good, key=lambda j: matching.heuristic_score(j, prefs, profile), reverse=True):
            others = [o for o in listed.get(matching.job_key(job), [])
                      if (o["source"], o["external_id"]) != (job["source"], job["external_id"])]
            if not any(matching.same_job(job, o) for o in others + picked):
                picked.append(job)
        return picked

    await portals.run(user_id, prefs, profile, shortlist, lambda j: matching.passes_filters(j, prefs, profile)[0],
                      emit, progress, save)

    st.step, st.phase = 2, "Filtering"
    pending = db.query("SELECT * FROM jobs WHERE user_id=? AND status='new' AND heuristic_score IS NULL", (user_id,))
    for job in pending:
        ok, reason = matching.passes_filters(job, prefs, profile)
        if ok:
            db.execute("UPDATE jobs SET heuristic_score=? WHERE id=?",
                       (matching.heuristic_score(job, prefs, profile), job["id"]))
        else:
            stats["filtered"] += 1
            db.execute("UPDATE jobs SET status='filtered', score_reason=? WHERE id=?", (f"Filtered: {reason}", job["id"]))

    hide_duplicates(user_id)

    to_score = jobs_to_score(user_id, top, run_no)
    threshold = int(prefs["min_match_score"])
    ai = await llm.service(user_id).status(refresh=True)
    if ai["error"]:
        emit(ai["error"], "warn")
    use_llm = bool(prefs.get("use_llm")) and ai["connected"]
    size = models.get(prefs["score_model"]).score_batch
    for i in range(0, len(to_score), size):
        batch = to_score[i:i + size]
        st.phase = f"Scoring jobs ({i + len(batch)} of {len(to_score)})"
        results: dict[int, dict] = {}
        if use_llm:
            try:
                results = await matching.llm_score_batch(user_id, batch, profile, prefs)
            except llm.LLMBadResponse as exc:
                emit(f"AI could not score {len(batch)} jobs ({exc}); using keyword scores for them", "warn")
            except llm.LLMUnavailable as exc:
                # Leave the rest as 'new' so the next run scores them with AI.
                emit(f"AI scoring paused: {exc}. {len(to_score) - i} jobs will be scored next run", "warn")
                break
        for job in batch:
            res = results.get(job["id"])
            if res:
                score, reason, missing = res["score"], res["reason"], res["missing"]
            else:
                score, reason, missing = job["heuristic_score"], "Keyword match score (AI not used)", []
            status = "matched" if score >= threshold else "low"
            stats["scored"] += 1
            stats["matched"] += int(status == "matched")
            db.execute("UPDATE jobs SET score=?, score_reason=?, missing_skills=?, status=?, updated_at=? WHERE id=?",
                       (score, reason, json.dumps(missing), status, db.now(), job["id"]))

    if prefs.get("auto_prepare_kits"):
        st.step = 3
        kit_jobs = db.query("SELECT * FROM jobs WHERE user_id=? AND status='matched' AND kit_json IS NULL "
                            "ORDER BY score DESC LIMIT ?", (user_id, int(prefs.get("max_kits_per_cycle") or 0)))
        size = models.get(prefs["letter_model"]).letter_batch
        for i in range(0, len(kit_jobs), size):
            batch = kit_jobs[i:i + size]
            st.phase = f"Writing letters ({i + len(batch)} of {len(kit_jobs)})"
            try:
                await prepare_kits(user_id, batch, profile, prefs, row.get("resume_text") or "",
                                   template_if_unavailable=not ai["connected"])
            except llm.LLMUnavailable as exc:
                emit(f"Letters paused: {exc}. {len(kit_jobs) - i} will be written next run", "warn")
                break
            stats["kits"] += len(batch)

    if prefs.get("contacts_per_run"):
        st.step = 3
        await contacts.find_for_run(user_id, prefs, emit, progress)

    if prefs.get("gmail_enabled"):
        st.step, st.phase = 4, "Checking email"
        try:
            emit(await mailsync.sync(user_id, prefs))
        except Exception as exc:  # noqa: BLE001
            emit(f"Gmail sync failed: {type(exc).__name__}: {str(exc)[:200]}", "warn")

    st.cycles += 1
    st.last_cycle_at = db.now()
    # Keep the database small: forget filtered-out postings after 30 days (cheaply re-filtered if seen again).
    cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).replace(microsecond=0).isoformat()
    db.execute("DELETE FROM jobs WHERE user_id=? AND status='filtered' AND found_at < ?", (user_id, cutoff))
    emit(f"Run finished: {stats['fetched']} jobs found, {stats['new']} new, "
         f"{stats['again']} already listed earlier, {stats['filtered']} filtered out, "
         f"{stats['scored']} scored, {stats['matched']} strong matches, {stats['kits']} letters written, "
         f"{max(0, db.llm_calls_today(user_id) - ai_before)} AI requests used")
    return stats


def hide_duplicates(user_id: int) -> None:
    """Keep one entry per job. Copies nobody has acted on point to it and no longer cost page loads or AI requests."""
    since = (datetime.now(timezone.utc) - timedelta(days=90)).replace(microsecond=0).isoformat()
    groups: dict = {}
    for r in db.query("SELECT id, company, title, location, status, LENGTH(COALESCE(description, '')) AS size FROM jobs "
                      "WHERE user_id=? AND status NOT IN ('filtered','duplicate') AND found_at >= ?", (user_id, since)):
        groups.setdefault(matching.job_key(r), []).append(r)
    groups.pop(None, None)
    untouched = ("new", "matched", "low")
    for rows in groups.values():
        kept: list[dict] = []
        for r in sorted(rows, key=lambda r: (r["status"] in untouched, r["status"] == "new", -r["size"])):
            original = next((k for k in kept if matching.same_job(k, r)), None)
            if original and r["status"] in untouched:
                db.execute("UPDATE jobs SET status='duplicate', duplicate_of=? WHERE id=?", (original["id"], r["id"]))
            else:
                kept.append(r)


def jobs_to_score(user_id: int, limit: int, run_no: int) -> list[dict]:
    """The best unscored jobs from each portal. Old ones that were never read are skipped, as there's little to judge."""
    picked = []
    for name in browser.PLATFORMS:
        picked += db.query("SELECT * FROM jobs WHERE user_id=? AND source=? AND status='new' AND heuristic_score IS NOT "
                           "NULL AND (LENGTH(COALESCE(description, '')) >= 100 OR last_run=?) ORDER BY "
                           "LENGTH(COALESCE(description, '')) >= 100 DESC, heuristic_score DESC, found_at DESC LIMIT ?",
                           (user_id, name, run_no, limit))
    return sorted(picked, key=lambda j: j["heuristic_score"], reverse=True)


async def prepare_kits(user_id: int, jobs: list[dict], profile: dict, prefs: dict, resume_text: str,
                       template_if_unavailable: bool = True) -> dict[int, dict]:
    kits = await writer.build_kits(user_id, jobs, profile, prefs, resume_text, template_if_unavailable)
    for job in jobs:
        kit = kits[job["id"]]
        new_status = "ready" if job["status"] in ("matched", "low", "new", "duplicate") else job["status"]
        db.execute("UPDATE jobs SET kit_json=?, status=?, updated_at=? WHERE id=?",
                   (json.dumps(kit), new_status, db.now(), job["id"]))
        note = "" if kit["generated_by"] == "gemini" else " (basic template)"
        db.log_event(user_id, f"Letter ready: {job['title']} at {job['company']}{note}")
    return kits
