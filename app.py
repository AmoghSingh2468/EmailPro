import csv
import io
import json
import os
import time
from datetime import datetime, timezone
from functools import wraps

from flask import (
    Flask,
    Response,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

import config
import copywriter
import db
import personalize
import preflight
import security
import store
import tracking
import transports
import validation
import worker


def utcnow():
    """Naive UTC timestamp — the single time source for the whole app."""
    return datetime.now(timezone.utc).replace(tzinfo=None)

app = Flask(__name__)
app.secret_key = config.SECRET_KEY
app.config.update(
    MAX_CONTENT_LENGTH=config.MAX_UPLOAD_BYTES,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)

db.migrate()
os.makedirs(config.UPLOAD_FOLDER, exist_ok=True)

PUBLIC_ENDPOINTS = {
    "login", "signup", "static", "track_open", "track_click",
    "unsubscribe", "unsubscribe_confirm", "healthz",
}
API_PREFIX = "/api/v1"


# ==========================================================================
# request lifecycle
# ==========================================================================


@app.before_request
def load_user():
    g.user = None
    user_id = session.get("user_id")
    if user_id:
        g.user = store.get_user(user_id)

    if request.path.startswith(API_PREFIX):
        return None

    if request.method == "POST" and request.endpoint not in ("track_open", "track_click"):
        if not security.csrf_ok(session, request.form.get("csrf_token")):
            abort(400, "This form expired. Reload the page and try again.")

    if request.endpoint in PUBLIC_ENDPOINTS or request.endpoint is None:
        return None
    if g.user is None:
        return redirect(url_for("login", next=request.path))
    return None


@app.context_processor
def inject_globals():
    context = {
        "csrf_token": security.issue_csrf(session),
        "ai_enabled": bool(config.GEMINI_API_KEY),
    }
    if getattr(g, "user", None):
        context["settings"] = store.get_settings(g.user["id"])
    return context


@app.template_filter("since")
def since(value):
    if not value:
        return "—"
    try:
        moment = datetime.strptime(str(value)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value
    seconds = (utcnow() - moment).total_seconds()
    for limit, unit, divisor in (
        (60, "s", 1), (3600, "m", 60), (86400, "h", 3600), (604800, "d", 86400)
    ):
        if seconds < limit:
            return f"{int(seconds // divisor)}{unit} ago"
    return moment.strftime("%d %b")


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


@app.route("/healthz")
def healthz():
    return jsonify(status="ok", time=utcnow().isoformat())


# ==========================================================================
# auth
# ==========================================================================


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if g.user:
        return redirect(url_for("index"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        if len(username) < 3:
            flash("Usernames need at least 3 characters.", "error")
        elif len(password) < 8:
            flash("Passwords need at least 8 characters.", "error")
        elif password != confirm:
            flash("Those passwords don't match.", "error")
        elif store.username_taken(username):
            flash("That username is taken.", "error")
        else:
            session["user_id"] = store.create_user(username, password)
            flash("Account created. You're in dry-run mode — nothing sends until you say so.",
                  "success")
            return redirect(url_for("index"))
    return render_template("signup.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("index"))
    if request.method == "POST":
        bucket = f"login:{request.remote_addr}"
        if security.rate_limited(bucket, limit=8, window_seconds=300):
            flash("Too many attempts. Wait a few minutes and try again.", "error")
            return render_template("login.html"), 429
        user = store.verify_login(
            request.form.get("username", "").strip(), request.form.get("password", "")
        )
        if user:
            session.clear()
            session["user_id"] = user["id"]
            return redirect(request.args.get("next") or url_for("index"))
        flash("That username and password don't match an account.", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# ==========================================================================
# dashboard
# ==========================================================================


@app.route("/")
@login_required
def index():
    uid = g.user["id"]
    return render_template(
        "index.html",
        counts=store.contact_counts(uid),
        totals=store.account_totals(uid),
        campaigns=store.list_campaigns(uid, limit=5),
        sent_today=store.sent_today(uid),
    )


# ==========================================================================
# contacts
# ==========================================================================


@app.route("/contacts")
@login_required
def contacts():
    uid = g.user["id"]
    kind = request.args.get("kind", "all")
    search = request.args.get("q", "").strip()
    return render_template(
        "contacts.html",
        rows=store.list_contacts(uid, kind=kind, search=search or None),
        counts=store.contact_counts(uid),
        kind=kind,
        search=search,
        active_job=_active_job(uid),
    )


def _active_job(user_id):
    with db.get_db() as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE user_id = ? AND state IN ('pending','running') "
            "ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
    return dict(row) if row else None


@app.route("/contacts/import", methods=["POST"])
@login_required
def import_contacts():
    uid = g.user["id"]
    file = request.files.get("csv_file")
    if not file or not file.filename:
        flash("Choose a CSV file first.", "error")
        return redirect(url_for("contacts"))
    if not file.filename.lower().endswith(".csv"):
        flash("Imports need a .csv file.", "error")
        return redirect(url_for("contacts"))

    text = file.stream.read().decode("utf-8", errors="ignore")
    settings = store.get_settings(uid)
    added, skipped, seen = 0, 0, 0

    sample = text[:2048]
    has_header = "@" not in sample.split("\n")[0]

    if has_header:
        reader = csv.DictReader(io.StringIO(text))
        fieldmap = {(name or "").strip().lower(): name for name in (reader.fieldnames or [])}

        def pick(row, *names):
            for name in names:
                key = fieldmap.get(name)
                if key and row.get(key):
                    return str(row[key]).strip()
            return ""

        for row in reader:
            email = pick(row, "email", "email address", "e-mail", "mail")
            if not email:
                continue
            seen += 1
            if not validation.is_valid_syntax(email):
                skipped += 1
                continue
            _, created = store.upsert_contact(
                uid, email,
                first_name=pick(row, "first_name", "first name", "firstname", "name"),
                last_name=pick(row, "last_name", "last name", "lastname", "surname"),
                company=pick(row, "company", "organisation", "organization", "account"),
            )
            added += int(created)
    else:
        cells = [cell for row in csv.reader(io.StringIO(text)) for cell in row]
        cleaned = validation.clean_list(cells, dedupe=settings["dedupe_enabled"])
        seen = len([c for c in cells if c.strip()])
        skipped = seen - len(cleaned)
        for email in cleaned:
            _, created = store.upsert_contact(uid, email)
            added += int(created)

    flash(f"Imported {added} new contacts from {seen} rows. {skipped} were unusable.", "success")

    if store.get_settings(uid)["verify_on_import"]:
        store.create_job(uid, None, "verify")
    store.create_job(uid, None, "enrich")
    flash("Verification and enrichment are running in the background.", "info")
    return redirect(url_for("contacts"))


@app.route("/contacts/enrich", methods=["POST"])
@login_required
def enrich_now():
    store.create_job(g.user["id"], None, "enrich")
    flash("Enrichment queued.", "success")
    return redirect(url_for("contacts"))


@app.route("/contacts/verify", methods=["POST"])
@login_required
def verify_now():
    store.create_job(g.user["id"], None, "verify")
    flash("Address verification queued.", "success")
    return redirect(url_for("contacts"))


@app.route("/contacts/delete", methods=["POST"])
@login_required
def delete_contacts():
    ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
    store.delete_contacts(g.user["id"], ids)
    flash(f"Removed {len(ids)} contacts.", "success")
    return redirect(url_for("contacts"))


@app.route("/suppression")
@login_required
def suppression():
    return render_template("suppression.html", rows=store.list_suppression(g.user["id"]))


@app.route("/suppression/add", methods=["POST"])
@login_required
def suppression_add():
    email = request.form.get("email", "").strip()
    if validation.is_valid_syntax(email):
        store.suppress(g.user["id"], email, "added manually")
        flash(f"{email} will not be contacted again.", "success")
    else:
        flash("That doesn't look like an email address.", "error")
    return redirect(url_for("suppression"))


# ==========================================================================
# campaigns
# ==========================================================================


@app.route("/campaigns")
@login_required
def campaigns():
    return render_template("campaigns.html", rows=store.list_campaigns(g.user["id"]))


@app.route("/compose", methods=["GET", "POST"])
@login_required
def compose():
    uid = g.user["id"]
    counts = store.contact_counts(uid)

    if request.method == "POST":
        subject = request.form.get("subject", "").strip()
        body = request.form.get("body", "")
        audience = request.form.get("audience", "all")
        name = request.form.get("name", "").strip() or subject[:60]

        ok, error = personalize.validate(body)
        if not ok:
            flash(f"The merge tags in that body aren't valid: {error}", "error")
            return redirect(url_for("compose"))
        if not subject or not body.strip():
            flash("A campaign needs both a subject and a body.", "error")
            return redirect(url_for("compose"))

        attachment_path = ""
        upload = request.files.get("attachment")
        if upload and upload.filename:
            filename = secure_filename(upload.filename)
            if filename:
                folder = os.path.join(config.UPLOAD_FOLDER, str(uid))
                os.makedirs(folder, exist_ok=True)
                attachment_path = os.path.join(folder, filename)
                upload.save(attachment_path)

        ab_enabled = request.form.get("ab_enabled") == "on"
        variants = request.form.get("ab_variants", "").strip()

        campaign_id = store.create_campaign(
            uid,
            name=name,
            subject=subject,
            body=body,
            audience=audience,
            status="draft",
            attachment_path=attachment_path,
            ab_enabled=1 if ab_enabled and variants else 0,
            ab_variants=variants,
            ab_fraction=float(request.form.get("ab_fraction", 0.3) or 0.3),
            ab_wait_minutes=int(request.form.get("ab_wait_minutes", 60) or 60),
            followup_days=int(request.form.get("followup_days", 0) or 0),
            followup_subject=request.form.get("followup_subject", "").strip(),
        )
        return redirect(url_for("campaign_detail", campaign_id=campaign_id))

    return render_template(
        "compose.html",
        counts=counts,
        tags=personalize.TAGS,
        default_body=store.DEFAULT_BODY,
        copy_available=copywriter.available(),
    )


@app.route("/campaigns/<int:campaign_id>")
@login_required
def campaign_detail(campaign_id):
    uid = g.user["id"]
    campaign = store.get_campaign(campaign_id, uid)
    if not campaign:
        abort(404)
    audience = store.contacts_for_audience(uid, campaign["audience"])
    inspection = json.loads(campaign["preflight_json"]) if campaign["preflight_json"] else None
    settings = store.get_settings(uid)

    return render_template(
        "campaign.html",
        campaign=campaign,
        stats=store.campaign_stats(campaign_id),
        variants=store.variant_stats(campaign_id),
        clicks=store.click_breakdown(campaign_id),
        recipients=store.campaign_recipients(campaign_id, limit=300),
        audience_size=len(audience),
        inspection=inspection,
        job=store.latest_job_for_campaign(campaign_id),
        preview_html=personalize.preview(
            campaign["body"],
            audience[0] if audience else None,
            sender_name=settings["sender_name"] or g.user["username"],
        ),
        preview_subject=personalize.preview(
            campaign["subject"], audience[0] if audience else None
        ),
        transport_label=transports.REGISTRY.get(settings["transport"],
                                                transports.ConsoleTransport).label,
        is_dry_run=settings["transport"] == "console",
    )


@app.route("/campaigns/<int:campaign_id>/preflight", methods=["POST"])
@login_required
def run_preflight(campaign_id):
    uid = g.user["id"]
    campaign = store.get_campaign(campaign_id, uid)
    if not campaign:
        abort(404)
    settings = store.get_settings(uid)
    result = preflight.run(
        campaign["subject"], campaign["body"],
        sender_email=settings["sender_email"], has_unsubscribe=True,
    )
    store.update_campaign(
        campaign_id, preflight_score=result["score"], preflight_json=json.dumps(result)
    )
    flash(f"Inspection complete: {result['score']}/100, {result['verdict']}.",
          "success" if result["score"] >= 75 else "warning")
    return redirect(url_for("campaign_detail", campaign_id=campaign_id))


@app.route("/campaigns/<int:campaign_id>/send", methods=["POST"])
@login_required
def send_campaign(campaign_id):
    uid = g.user["id"]
    campaign = store.get_campaign(campaign_id, uid)
    if not campaign:
        abort(404)

    if campaign["status"] in ("sending", "queued"):
        flash("That campaign is already on its way.", "warning")
        return redirect(url_for("campaign_detail", campaign_id=campaign_id))

    if not campaign["preflight_json"]:
        flash("Run the postal inspection before dispatching.", "error")
        return redirect(url_for("campaign_detail", campaign_id=campaign_id))

    result = json.loads(campaign["preflight_json"])
    if result["blocking"] and request.form.get("override") != "1":
        flash(f"Held: the inspection scored {result['score']}/100. "
              "Fix the flagged items, or send anyway from the inspection panel.", "error")
        return redirect(url_for("campaign_detail", campaign_id=campaign_id))

    audience = store.contacts_for_audience(uid, campaign["audience"])
    if not audience:
        flash("No contacts match that audience yet.", "error")
        return redirect(url_for("campaign_detail", campaign_id=campaign_id))

    if campaign["ab_enabled"]:
        variant_count = len([v for v in campaign["ab_variants"].split("\n") if v.strip()])
        test_size = max(variant_count, int(len(audience) * campaign["ab_fraction"]))
        test_group = audience[:test_size]
        entries = [
            (c["id"], c["email"], chr(65 + (i % variant_count)))
            for i, c in enumerate(test_group)
        ]
    else:
        entries = [(c["id"], c["email"], "A") for c in audience]

    store.add_recipients(campaign_id, entries)
    store.update_campaign(campaign_id, status="queued")
    store.create_job(uid, campaign_id, "send", total=len(entries))
    flash(f"Queued {len(entries)} messages.", "success")
    return redirect(url_for("campaign_detail", campaign_id=campaign_id))


@app.route("/campaigns/<int:campaign_id>/resume", methods=["POST"])
@login_required
def resume_campaign(campaign_id):
    uid = g.user["id"]
    if not store.get_campaign(campaign_id, uid):
        abort(404)
    remaining = store.queued_recipients(campaign_id)
    if not remaining:
        flash("Nothing left in the queue for that campaign.", "warning")
    else:
        store.update_campaign(campaign_id, status="queued")
        store.create_job(uid, campaign_id, "send", total=len(remaining))
        flash(f"Resumed — {len(remaining)} messages still to go.", "success")
    return redirect(url_for("campaign_detail", campaign_id=campaign_id))


@app.route("/campaigns/<int:campaign_id>/stream")
@login_required
def campaign_stream(campaign_id):
    """Server-Sent Events feed of dispatch progress."""
    uid = g.user["id"]
    if not store.get_campaign(campaign_id, uid):
        abort(404)

    def events():
        last = None
        for _ in range(1200):  # ~10 minutes at 0.5s
            job = store.latest_job_for_campaign(campaign_id)
            stats = store.campaign_stats(campaign_id)
            payload = {
                "state": job["state"] if job else "none",
                "message": job["message"] if job else "",
                "progress": job["progress"] if job else 0,
                "total": job["total"] if job else 0,
                "sent": stats["sent"],
                "failed": stats["failed"],
                "queued": stats["queued"],
                "pct": stats["progress_pct"],
            }
            blob = json.dumps(payload)
            if blob != last:
                yield f"data: {blob}\n\n"
                last = blob
            if payload["state"] in ("done", "failed", "paused"):
                yield "event: end\ndata: {}\n\n"
                return
            time.sleep(0.5)

    return Response(
        events(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/campaigns/<int:campaign_id>/report.csv")
@login_required
def campaign_report(campaign_id):
    uid = g.user["id"]
    if not store.get_campaign(campaign_id, uid):
        abort(404)
    rows = store.campaign_recipients(campaign_id, limit=100000)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["email", "variant", "status", "attempts", "error", "sent_at",
                     "opened", "clicked"])
    for row in rows:
        writer.writerow([
            row["email"], row["variant"], row["status"], row["attempts"],
            row["error"], row["sent_at"],
            "yes" if store.event_exists(row["id"], "open") else "no",
            "yes" if store.event_exists(row["id"], "click") else "no",
        ])

    return send_file(
        io.BytesIO(output.getvalue().encode("utf-8")),
        mimetype="text/csv", as_attachment=True,
        download_name=f"campaign-{campaign_id}-manifest.csv",
    )


@app.route("/compose/suggest", methods=["POST"])
@login_required
def suggest_subjects():
    data = request.get_json(silent=True) or {}
    lines, source = copywriter.variants(data.get("subject", ""), data.get("body", ""))
    return jsonify(variants=lines, source=source)


@app.route("/compose/tailor", methods=["POST"])
@login_required
def tailor_body():
    data = request.get_json(silent=True) or {}
    text, source = copywriter.tailor(
        data.get("body", ""), data.get("segment", "business"), data.get("subject", "")
    )
    return jsonify(body=text, source=source)


# ==========================================================================
# analytics
# ==========================================================================


@app.route("/analytics")
@login_required
def analytics():
    uid = g.user["id"]
    hours = {row["hour"]: row["opens"] for row in store.engagement_by_hour(uid)}
    return render_template(
        "analytics.html",
        totals=store.account_totals(uid),
        campaigns=store.list_campaigns(uid, limit=20),
        stats_for={c["id"]: store.campaign_stats(c["id"]) for c in store.list_campaigns(uid, 20)},
        hours=[(h, hours.get(h, 0)) for h in range(24)],
        peak=max(hours.values()) if hours else 0,
    )


# ==========================================================================
# tracking endpoints
# ==========================================================================


@app.route("/t/o/<token>.gif")
def track_open(token):
    recipient_id = tracking.decode_open(token)
    if recipient_id:
        recipient = store.get_recipient(recipient_id)
        if recipient and not store.event_exists(recipient_id, "open"):
            campaign = store.get_campaign(recipient["campaign_id"])
            if campaign:
                store.record_event(campaign["user_id"], "open", campaign["id"],
                                   recipient_id, recipient["email"])
    return Response(
        tracking.PIXEL, mimetype="image/gif",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
    )


@app.route("/t/c/<token>")
def track_click(token):
    recipient_id, target = tracking.decode_click(token)
    if not target:
        abort(404)
    recipient = store.get_recipient(recipient_id)
    if recipient:
        campaign = store.get_campaign(recipient["campaign_id"])
        if campaign:
            if not store.event_exists(recipient_id, "open"):
                store.record_event(campaign["user_id"], "open", campaign["id"],
                                   recipient_id, recipient["email"])
            store.record_event(campaign["user_id"], "click", campaign["id"],
                               recipient_id, recipient["email"], target)
    return redirect(target, code=302)


@app.route("/u/<token>", methods=["GET"])
def unsubscribe(token):
    user_id, email, _ = tracking.decode_unsubscribe(token)
    if not email:
        abort(404)
    return render_template("unsubscribe.html", email=email, token=token, done=False)


@app.route("/u/<token>", methods=["POST"])
def unsubscribe_confirm(token):
    user_id, email, recipient_id = tracking.decode_unsubscribe(token)
    if not email:
        abort(404)
    store.suppress(user_id, email, "unsubscribed")
    campaign_id = None
    if recipient_id:
        recipient = store.get_recipient(recipient_id)
        campaign_id = recipient["campaign_id"] if recipient else None
    store.record_event(user_id, "unsubscribe", campaign_id, recipient_id, email)
    return render_template("unsubscribe.html", email=email, token=token, done=True)


# ==========================================================================
# settings
# ==========================================================================


@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings_view():
    uid = g.user["id"]
    if request.method == "POST":
        credential = request.form.get("credential", "")
        keep = credential == "" and request.form.get("credential_on_file") == "1"
        store.update_settings(
            uid,
            sender_email=request.form.get("sender_email", "").strip(),
            sender_name=request.form.get("sender_name", "").strip(),
            transport=request.form.get("transport", transports.DEFAULT),
            credential=credential,
            keep_credential=keep,
            email_delay=max(0, int(request.form.get("email_delay", 3) or 0)),
            daily_cap=max(1, int(request.form.get("daily_cap", 450) or 450)),
            dedupe_enabled=request.form.get("dedupe_enabled") == "on",
            verify_on_import=request.form.get("verify_on_import") == "on",
        )
        flash("Settings saved.", "success")
        return redirect(url_for("settings_view"))

    settings = store.get_settings(uid)
    return render_template(
        "settings.html",
        settings=settings,
        transports=transports.choices(),
        keys=store.list_api_keys(uid),
        new_key=session.pop("_new_api_key", None),
    )


@app.route("/settings/test", methods=["POST"])
@login_required
def test_transport():
    settings = store.get_settings(g.user["id"])
    transport = transports.build(
        settings["transport"], settings["sender_email"],
        settings["sender_name"], settings["credential"],
    )
    ok, message = transport.verify()
    flash(message, "success" if ok else "error")
    return redirect(url_for("settings_view"))


@app.route("/settings/keys", methods=["POST"])
@login_required
def create_key():
    label = request.form.get("label", "").strip() or "Untitled key"
    session["_new_api_key"] = store.create_api_key(g.user["id"], label)
    flash("Key created. Copy it now — it is not shown again.", "success")
    return redirect(url_for("settings_view"))


@app.route("/settings/keys/<int:key_id>/delete", methods=["POST"])
@login_required
def delete_key(key_id):
    store.delete_api_key(g.user["id"], key_id)
    flash("Key revoked.", "success")
    return redirect(url_for("settings_view"))


# ==========================================================================
# REST API
# ==========================================================================


def api_auth():
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    return store.user_for_api_key(header[7:].strip())


def api_view(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user_id = api_auth()
        if not user_id:
            return jsonify(error="Provide a valid API key as a bearer token."), 401
        return view(user_id, *args, **kwargs)

    return wrapped


@app.route(f"{API_PREFIX}/contacts", methods=["GET"])
@api_view
def api_contacts(user_id):
    return jsonify(
        contacts=store.list_contacts(user_id, kind=request.args.get("kind", "all"), limit=200),
        counts=store.contact_counts(user_id),
    )


@app.route(f"{API_PREFIX}/contacts", methods=["POST"])
@api_view
def api_add_contact(user_id):
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip()
    if not validation.is_valid_syntax(email):
        return jsonify(error="A valid email address is required."), 400
    contact_id, created = store.upsert_contact(
        user_id, email,
        first_name=data.get("first_name", ""), last_name=data.get("last_name", ""),
        company=data.get("company", ""),
    )
    return jsonify(id=contact_id, created=created), 201 if created else 200


@app.route(f"{API_PREFIX}/campaigns", methods=["GET"])
@api_view
def api_campaigns(user_id):
    rows = store.list_campaigns(user_id)
    for row in rows:
        row["stats"] = store.campaign_stats(row["id"])
    return jsonify(campaigns=rows)


@app.route(f"{API_PREFIX}/campaigns/<int:campaign_id>", methods=["GET"])
@api_view
def api_campaign(user_id, campaign_id):
    campaign = store.get_campaign(campaign_id, user_id)
    if not campaign:
        return jsonify(error="No campaign with that id."), 404
    campaign["stats"] = store.campaign_stats(campaign_id)
    campaign["variants"] = store.variant_stats(campaign_id)
    return jsonify(campaign=campaign)


@app.route(f"{API_PREFIX}/preflight", methods=["POST"])
@api_view
def api_preflight(user_id):
    data = request.get_json(silent=True) or {}
    settings = store.get_settings(user_id)
    return jsonify(
        preflight.run(
            data.get("subject", ""), data.get("body", ""),
            sender_email=data.get("sender_email") or settings["sender_email"],
        )
    )


# ==========================================================================
# errors
# ==========================================================================


@app.errorhandler(404)
def not_found(_):
    return render_template("error.html", code=404,
                           message="That page isn't on the manifest."), 404


@app.errorhandler(400)
def bad_request(error):
    return render_template("error.html", code=400,
                           message=getattr(error, "description", "Bad request.")), 400


@app.errorhandler(413)
def too_large(_):
    return render_template(
        "error.html", code=413,
        message=f"That file is over the {config.MAX_UPLOAD_BYTES // (1024 * 1024)}MB limit.",
    ), 413


@app.errorhandler(500)
def server_error(_):
    return render_template("error.html", code=500,
                           message="Something broke on our side."), 500


if __name__ == "__main__":
    worker.start()
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", threaded=True)
