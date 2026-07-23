"""
The dispatch engine.

The original version sent inside the request handler, sleeping between
messages. A two-hundred contact campaign therefore held a web worker for
seventeen minutes and the browser gave up long before the run finished.

Here a campaign is a row in `jobs`, claimed by a background thread. The
request handler creates the job and returns immediately; the browser
follows progress over Server-Sent Events. Everything the run needs is in
the database, so progress survives a restart and a second process can pick
up an interrupted campaign.

The thread pool is deliberately the smallest thing that works. `claim_job`
takes jobs with a conditional UPDATE, so the storage layer — not the
scheduler — guarantees a job runs once. Swapping this module for Celery or
RQ means reimplementing `run_job` against the same store functions; nothing
else in the application knows how jobs are executed.

Responsibilities beyond sending:

  retries          4xx replies are re-queued with backoff, 5xx suppress the
                   contact permanently
  circuit breaker  a run whose bounce rate passes the threshold pauses
                   itself rather than burning sender reputation
  daily cap        respects the provider's limit, defers the remainder
  A/B decisions    picks the winning subject line after the wait window
  follow-ups       re-sends to non-openers on schedule
"""

import logging
import threading
import time
from datetime import datetime, timedelta, timezone

import config
import personalize
import store
import tracking
import transports


def utcnow():
    """Naive UTC timestamp — the single time source for the whole app."""
    return datetime.now(timezone.utc).replace(tzinfo=None)

log = logging.getLogger("emailpro.worker")

_stop = threading.Event()
_threads = []


def _now():
    return utcnow().strftime("%Y-%m-%d %H:%M:%S")


def _later(**delta):
    return (utcnow() + timedelta(**delta)).strftime("%Y-%m-%d %H:%M:%S")


# ==========================================================================
# campaign send
# ==========================================================================


def _headers(user_id, email, recipient_id, unsub_url):
    return {
        "List-Unsubscribe": f"<{unsub_url}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        "X-EmailPro-Recipient": str(recipient_id),
        "Precedence": "bulk",
    }


def _subject_for(campaign, recipient):
    """Resolve the subject line, honouring an A/B variant assignment."""
    if not campaign["ab_enabled"]:
        return campaign["subject"]
    variants = [v for v in (campaign["ab_variants"] or "").split("\n") if v.strip()]
    if not variants:
        return campaign["subject"]
    if campaign["ab_winner"]:
        return campaign["ab_winner"]
    index = ord(recipient["variant"][:1].upper()) - 65
    if 0 <= index < len(variants):
        return variants[index].strip()
    return campaign["subject"]


def run_send(job):
    campaign = store.get_campaign(job["campaign_id"])
    if not campaign:
        store.update_job(job["id"], state="failed", message="Campaign no longer exists.")
        return

    user_id = campaign["user_id"]
    settings = store.get_settings(user_id)
    transport = transports.build(
        settings["transport"],
        sender_email=settings["sender_email"],
        sender_name=settings["sender_name"],
        credential=settings["credential"],
    )

    try:
        transport.open()
    except transports.TransportError as exc:
        store.update_job(job["id"], state="failed", message=str(exc))
        store.update_campaign(campaign["id"], status="failed")
        return

    queued = store.queued_recipients(campaign["id"])
    total = store.campaign_stats(campaign["id"])["total"]
    store.update_job(job["id"], total=total, message="Dispatching")
    store.update_campaign(campaign["id"], status="sending", started_at=_now())

    delay = max(0, settings["email_delay"])
    remaining_today = max(0, settings["daily_cap"] - store.sent_today(user_id))
    sent = failed = 0
    deferred = False

    try:
        for recipient in queued:
            if _stop.is_set():
                break

            if remaining_today <= 0:
                deferred = True
                break

            if store.is_suppressed(user_id, recipient["email"]):
                store.mark_recipient(recipient["id"], "skipped", "on suppression list")
                continue

            contact = None
            if recipient["contact_id"]:
                matches = store.list_contacts(user_id, search=recipient["email"], limit=1)
                contact = matches[0] if matches else None
            contact = contact or {"email": recipient["email"]}

            unsub = tracking.unsubscribe_url(user_id, recipient["email"], recipient["id"])
            context = personalize.context_for(
                contact, sender_name=settings["sender_name"], unsubscribe_url=unsub
            )
            subject = personalize.render(_subject_for(campaign, recipient), context)
            body = personalize.render(campaign["body"], context)
            tracked_body = tracking.rewrite_links(body, recipient["id"])
            html = tracking.build_html(tracked_body, recipient["id"], unsub)
            plain = f"{tracked_body}\n\n---\nUnsubscribe: {unsub}\n"

            result = transport.send(
                recipient["email"], subject, plain, html_body=html,
                headers=_headers(user_id, recipient["email"], recipient["id"], unsub),
                attachment_path=campaign["attachment_path"] or None,
            )

            attempts = recipient["attempts"] + 1
            if result.ok:
                sent += 1
                remaining_today -= 1
                store.mark_recipient(recipient["id"], "sent", attempts=attempts)
                store.record_event(user_id, "sent", campaign["id"], recipient["id"],
                                   recipient["email"])
            elif result.permanent:
                failed += 1
                store.mark_recipient(recipient["id"], "failed", result.error, attempts)
                store.record_event(user_id, "bounce", campaign["id"], recipient["id"],
                                   recipient["email"], result.error)
                store.suppress(user_id, recipient["email"], f"hard bounce: {result.error}")
            elif result.retryable and attempts < config.MAX_SEND_RETRIES:
                store.mark_recipient(recipient["id"], "queued", result.error, attempts)
                time.sleep(min(30, 2 ** attempts))
            else:
                failed += 1
                store.mark_recipient(recipient["id"], "failed", result.error, attempts)

            processed = sent + failed
            store.update_job(job["id"], progress=processed,
                             message=f"{sent} sent, {failed} failed")

            # Circuit breaker: stop a run that is visibly damaging reputation.
            if (processed >= config.BOUNCE_CIRCUIT_MIN_SAMPLE
                    and failed / processed > config.BOUNCE_CIRCUIT_THRESHOLD):
                store.update_campaign(campaign["id"], status="paused")
                store.update_job(
                    job["id"], state="paused",
                    message=(f"Paused automatically: {failed} of {processed} failed, "
                             f"above the {int(config.BOUNCE_CIRCUIT_THRESHOLD * 100)}% threshold."),
                )
                return

            if delay:
                for _ in range(delay * 10):
                    if _stop.is_set():
                        break
                    time.sleep(0.1)
    finally:
        transport.close()

    if deferred:
        store.create_job(user_id, campaign["id"], "send", run_after=_later(hours=12))
        store.update_campaign(campaign["id"], status="throttled")
        store.update_job(job["id"], state="done",
                         message="Daily cap reached. The rest resumes automatically.")
        return

    if campaign["ab_enabled"] and not campaign["ab_winner"]:
        store.update_campaign(campaign["id"], status="ab_waiting")
        store.update_job(job["id"], state="done", progress=sent + failed,
                         message=f"Test batch away: {sent} sent. Waiting to pick a winner.")
        return

    store.update_campaign(campaign["id"], status="sent", finished_at=_now())
    store.update_job(job["id"], state="done", progress=sent + failed,
                     message=f"Finished: {sent} sent, {failed} failed.")


# ==========================================================================
# enrichment as a job
# ==========================================================================


def run_enrich(job):
    import enrichment

    user_id = job["user_id"]
    contacts = store.unenriched_contacts(user_id)
    store.update_job(job["id"], total=len(contacts), message="Reading domains")

    def progress(done, total):
        store.update_job(job["id"], progress=done, message=f"{done} of {total} enriched")

    counts = enrichment.enrich_contacts(user_id, contacts, progress_cb=progress)
    source = "Gemini" if counts.get("gemini") else "the offline heuristic"
    store.update_job(
        job["id"], state="done", progress=counts["total"],
        message=(f"Enriched {counts['total']} contacts across {counts['domains']} domains "
                 f"using {source}."),
    )


def run_verify(job):
    import validation

    user_id = job["user_id"]
    contacts = store.ungraded_contacts(user_id)
    store.update_job(job["id"], total=len(contacts), message="Checking addresses")

    grades = {}
    for index, contact in enumerate(contacts):
        letter, reason = validation.grade(contact["email"])
        store.upsert_contact(user_id, contact["email"], grade=letter, grade_reason=reason)
        grades[letter] = grades.get(letter, 0) + 1
        if index % 10 == 0:
            store.update_job(job["id"], progress=index + 1)

    summary = ", ".join(f"{count} {letter}" for letter, count in sorted(grades.items()))
    store.update_job(job["id"], state="done", progress=len(contacts),
                     message=f"Graded {len(contacts)} addresses: {summary or 'none'}.")


# ==========================================================================
# scheduled decisions
# ==========================================================================


def decide_ab_winners():
    """Promote the best-performing subject line once the wait window closes."""
    for campaign in store.pending_ab_decisions():
        started = campaign["started_at"] or campaign["created_at"]
        try:
            began = datetime.strptime(started[:19], "%Y-%m-%d %H:%M:%S")
        except (ValueError, TypeError):
            continue
        if utcnow() < began + timedelta(minutes=campaign["ab_wait_minutes"]):
            continue

        stats = store.variant_stats(campaign["id"])
        if not stats:
            continue
        best = max(stats, key=lambda s: (s["open_rate"], s["sent"]))
        variants = [v.strip() for v in (campaign["ab_variants"] or "").split("\n") if v.strip()]
        index = ord(best["variant"][:1].upper()) - 65
        winner = variants[index] if 0 <= index < len(variants) else campaign["subject"]

        store.update_campaign(
            campaign["id"], ab_winner=winner, ab_decided_at=_now(), status="queued"
        )

        # Send the held-back remainder using the winning line.
        contacts = store.contacts_for_audience(campaign["user_id"], campaign["audience"])
        already = {r["email"] for r in store.campaign_recipients(campaign["id"], limit=100000)}
        rest = [c for c in contacts if c["email"] not in already]
        if rest:
            store.add_recipients(campaign["id"], [(c["id"], c["email"], "W") for c in rest])
            store.create_job(campaign["user_id"], campaign["id"], "send", total=len(rest))
        else:
            store.update_campaign(campaign["id"], status="sent", finished_at=_now())


def schedule_followups():
    """Queue a follow-up campaign to everyone who did not open the original."""
    for campaign in store.pending_followups():
        finished = campaign["finished_at"] or campaign["started_at"]
        try:
            done_at = datetime.strptime(finished[:19], "%Y-%m-%d %H:%M:%S")
        except (ValueError, TypeError):
            continue
        if utcnow() < done_at + timedelta(days=campaign["followup_days"]):
            continue

        pending = store.non_openers(campaign["id"])
        store.update_campaign(campaign["id"], followup_done=1)
        if not pending:
            continue

        follow_id = store.create_campaign(
            campaign["user_id"],
            name=f"{campaign['name'] or 'Campaign'} — follow-up",
            subject=campaign["followup_subject"] or f"Re: {campaign['subject']}",
            body=campaign["body"],
            audience=campaign["audience"],
            status="queued",
            parent_id=campaign["id"],
            preflight_score=campaign["preflight_score"],
        )
        store.add_recipients(
            follow_id, [(r["contact_id"], r["email"], "A") for r in pending]
        )
        store.create_job(campaign["user_id"], follow_id, "send", total=len(pending))


# ==========================================================================
# loop
# ==========================================================================

HANDLERS = {"send": run_send, "enrich": run_enrich, "verify": run_verify}


def run_job(job):
    handler = HANDLERS.get(job["type"])
    if handler is None:
        store.update_job(job["id"], state="failed", message=f"Unknown job type {job['type']!r}")
        return
    try:
        handler(job)
    except Exception as exc:  # noqa: BLE001 - a bad job must not kill the worker
        log.exception("job %s failed", job["id"])
        store.update_job(job["id"], state="failed", message=f"{type(exc).__name__}: {exc}")
        if job["campaign_id"]:
            store.update_campaign(job["campaign_id"], status="failed")


def _loop(interval=1.0):
    ticks = 0
    while not _stop.is_set():
        try:
            job = store.claim_job()
            if job:
                run_job(job)
                continue
            ticks += 1
            if ticks % 30 == 0:
                decide_ab_winners()
                schedule_followups()
        except Exception:  # noqa: BLE001
            log.exception("worker loop error")
        _stop.wait(interval)


def start(workers=1):
    """Start background workers. Safe to call once per process."""
    if _threads:
        return
    _stop.clear()
    for index in range(workers):
        thread = threading.Thread(target=_loop, name=f"emailpro-worker-{index}", daemon=True)
        thread.start()
        _threads.append(thread)


def stop():
    _stop.set()
    for thread in _threads:
        thread.join(timeout=3)
    _threads.clear()


def drain(limit=200):
    """Run every pending job synchronously. Used by tests and the CLI."""
    processed = 0
    while processed < limit:
        job = store.claim_job()
        if not job:
            break
        run_job(job)
        processed += 1
    return processed
