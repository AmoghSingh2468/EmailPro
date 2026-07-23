# EmailPro — Dispatch Manifest

A campaign platform built around the part most tools skip: **whether the
message actually reaches the inbox.**

Import a contact list, grade every address, resolve every domain to an
organisation, score the draft the way a receiving spam filter would, then
dispatch in the background and measure what came back.

Runs end to end with no credentials and no network. New accounts start in
dry run, where messages are written to disk as real `.eml` files.

```bash
pip install -r requirements-dev.txt
python manage.py demo      # seeds a demo account with sample contacts
python manage.py serve     # http://127.0.0.1:5000  —  demo / demo-password
```

---

## Why this exists

The first version of this project did two things: it looped over a CSV
calling `smtplib`, and it asked a model to sort addresses into "business"
and "individual". Both worked. Neither was interesting, and one of them
was quietly broken.

**The loop was broken.** It slept between sends inside the request
handler, so a 200-contact campaign held a web worker for seventeen minutes
while the browser timed out. **The classifier was decorative.** It sorted
a list, and nothing downstream used the result.

Rebuilding around those two problems is what produced everything below.

---

## What it does

### Deliverability preflight

Reaching a mail *server* is easy. Reaching an *inbox* is the actual
problem, and it is invisible in most campaign tools. Before a campaign can
dispatch, it is scored 0–100 across two families of check:

**Content** — spam-trigger vocabulary, shouting, exclamation density,
text-to-link ratio, link shorteners, subject construction and length,
presence of merge tags, presence of an unsubscribe affordance.

**Identity** — live DNS lookups for SPF, DKIM, DMARC and MX on the sending
domain. Whether a domain publishes these is the single largest factor in
whether Gmail trusts it, and almost nothing surfaces it at compose time.

The result renders as a postmark stamp with an itemised deduction ledger,
so the writer sees exactly what is costing them placement. A campaign
cannot be sent before inspection, and a score below 40 is held unless
explicitly overridden.

DNS checks need `dnspython` and a network. Without either, they report
**unverified** and carry no deduction — the score is only ever built from
evidence actually gathered.

### Contact enrichment that earns its keep

The rewrite asks a different question of the model — not *which bucket is
this address in*, but *who is this person and where do they work*.

Three properties make it cheap and reliable:

1. **Domains are classified, not addresses.** Thirty contacts at one
   company is one unit of work, cached permanently in `domain_cache`.
2. **Requests are batched**, so a 5,000-contact list is a few dozen calls
   rather than one prompt that overflows the output limit.
3. **Every path has a deterministic fallback.** No key, no network, bad
   JSON, quota exhausted — enrichment still completes, flagged as
   heuristic so the interface can say so honestly.

The output — kind, industry, company, region, seniority, role-account
flag, confidence — then drives merge tags and the per-segment rewrite.
That is what finally makes the business/individual split do real work: the
same draft becomes a formal, outcome-led message for a business contact
and a shorter, plainer one for an individual.

### Background dispatch

A campaign is a row in `jobs`, claimed by a worker thread with a
conditional `UPDATE`, so the storage layer — not the scheduler —
guarantees a job runs once. The request handler returns immediately; the
browser follows progress over Server-Sent Events.

Beyond sending, the engine handles:

| Concern | Behaviour |
|---|---|
| **Retries** | 4xx replies re-queue with exponential backoff; 5xx suppress the contact permanently |
| **Circuit breaker** | A run whose failure rate passes the threshold pauses itself rather than burning sender reputation |
| **Daily cap** | Respects the provider limit and defers the remainder to the next day automatically |
| **A/B decisions** | Promotes the winning subject line by open rate after the wait window, then sends to everyone held back |
| **Follow-ups** | Re-sends to non-openers on schedule, as a linked child campaign |

Because state lives in the database rather than in memory, progress
survives a restart and an interrupted campaign can be resumed.

### Tracking, suppression and compliance

Open pixel and click redirects carry **signed, purpose-bound tokens** —
never raw row ids. A token minted for unsubscribe cannot be replayed as an
open, and links cannot be enumerated to attribute engagement to someone
else.

Unsubscribes and hard bounces flow into a permanent suppression table that
every future send filters against, and messages carry `List-Unsubscribe`
and `List-Unsubscribe-Post` headers for one-click removal in Gmail.

**An honest limitation:** Gmail proxies and caches images, and Apple Mail
Privacy Protection pre-fetches them. Open rates are a directional signal,
not a headcount. Click tracking is measured server-side on redirect and is
reliable. The analytics view says so rather than presenting both as
equally solid.

---

## Architecture

```
                    ┌──────────────┐
   browser ────────▶│    app.py    │  routes, CSRF, SSE, REST API
                    └──────┬───────┘
                           │  creates job rows
                    ┌──────▼───────┐
                    │   store.py   │  every SQL statement lives here
                    └──────┬───────┘
                           │
        ┌──────────────────┼──────────────────┐
        │                  │                  │
 ┌──────▼──────┐   ┌───────▼──────┐   ┌───────▼───────┐
 │  worker.py  │   │ preflight.py │   │ enrichment.py │
 │  dispatch   │   │  scoring +   │   │ batched, DNS  │
 │  retries    │   │  DNS auth    │   │ domain cache  │
 │  A/B, caps  │   └──────────────┘   └───────────────┘
 └──────┬──────┘
        │  Transport interface
 ┌──────▼──────────────────────┐
 │ transports/                 │
 │   console.py   dry run      │
 │   smtp_transport.py  Gmail  │
 └─────────────────────────────┘
```

| Module | Responsibility |
|---|---|
| `app.py` | Routes, CSRF, SSE stream, tracking endpoints, REST API |
| `store.py` | Data access — the only module containing SQL |
| `db.py` | Connection handling and versioned migrations |
| `worker.py` | Job loop, campaign engine, A/B decisions, follow-ups |
| `preflight.py` | Spam scoring and DNS authentication checks |
| `enrichment.py` | Batched, domain-cached contact enrichment |
| `validation.py` | Address grading (A–F) with MX lookup |
| `personalize.py` | Sandboxed merge-tag rendering |
| `tracking.py` | Signed open/click/unsubscribe tokens, HTML wrapper |
| `copywriter.py` | Subject variants and per-segment rewrites |
| `security.py` | Encryption, token signing, CSRF, rate limiting |
| `transports/` | Pluggable sending providers |

### Design decisions worth defending

**SQLite with a hand-rolled migration runner.** Migrations are an ordered
list applied against `PRAGMA user_version`, so upgrading is one call with
no external tooling. Alembic is the right answer once this moves to
Postgres; for a single-file deployment it is ceremony.

**Threads, not Celery.** `claim_job` is the whole scheduler contract.
Swapping this for Celery or RQ means reimplementing `run_job` against the
same store functions — nothing else in the application knows how jobs are
executed. Redis was not worth a mandatory dependency at this size.

**Dry run as the default transport.** It makes the application
demonstrable with no credentials, lets the test suite exercise the real
engine instead of a mock, and means nobody's first experiment lands in a
real inbox.

**A sandboxed template engine.** Campaign bodies are user-authored
templates rendered per recipient — untrusted input executing in a template
engine. `SandboxedEnvironment` means a body containing
`{{ ''.__class__ }}` raises rather than escaping into the interpreter.
There is a test for exactly that.

---

## Design language

The interface keeps the mail-room manifest identity: ink-navy ground,
brass accent, and a rotated dashed postmark stamp as the only status
device. Five colours were added, each carrying a distinction the original
four could not express:

| Token | Meaning | Why it was needed |
|---|---|---|
| `--paper` | Preview surfaces | A message rendered on the dark ground misrepresents what the recipient sees |
| `--iris` | Machine-written or inferred | Nothing else could separate model output from user input |
| `--ember` | Caution | `warning` and `failed` were both clay, which made preflight scoring meaningless |
| `--oxblood` | Suppressed, terminal | A hard bounce is not a retryable failure and should not look like one |
| `--brass-hi` | Clicked | The engagement funnel wants heat, not three unrelated hues |

Two rules keep it disciplined. **Iris is a promise:** anything wearing it
was produced by a model, carries a confidence value, and stays editable.
**Paper is quarantined:** it appears only inside a preview frame with a
torn edge, and never bleeds into chrome.

---

## Setup

### Configuration

Copy `.env.example` to `.env`. Only one variable matters in development:

```
EMAILPRO_SECRET_KEY=something-long-and-random
```

It backs sessions, signed tracking links and credential encryption.
Changing it invalidates every stored app password and every live tracking
link.

`EMAILPRO_BASE_URL` must match how recipients actually reach the app, or
tracking links silently break. `GEMINI_API_KEY` is optional — without it,
enrichment falls back to heuristics and the interface says so.

### Connecting a real mailbox

Settings → choose **Gmail / SMTP**, enter your address and a 16-character
**App Password** (Google Account → Security → App passwords, with 2-Step
Verification enabled). Credentials are encrypted with Fernet before they
touch the database. Use **Test the connection** before sending anything.

Send a campaign to your own addresses first.

### Regenerating the icon

The favicon set is generated from the same tokens as the interface, so the
tab icon and the nav mark stay the same object:

```bash
pip install pillow
python tools/make_favicon.py
```

Produces `favicon.ico`, `apple-touch-icon.png` and the 192/512 PWA icons in
`static/`. Edit `static/favicon.svg` for the vector version, which modern
browsers prefer.

### Commands

```bash
make run        # web app with an in-process worker
make worker     # worker only (for multi-replica deployments)
make test       # 43 tests
make cover      # coverage report
make lint       # ruff
make docker     # docker compose up --build
```

### Deployment

`docker compose up --build` runs the web tier and the worker as separate
services sharing a volume. The web tier uses gunicorn with threads rather
than processes, because the SSE progress stream holds a connection open
for the length of a run.

---

## REST API

Create a key in Settings, then pass it as a bearer token:

```bash
curl -H "Authorization: Bearer ep_..." http://127.0.0.1:5000/api/v1/contacts

curl -X POST http://127.0.0.1:5000/api/v1/preflight \
     -H "Authorization: Bearer ep_..." \
     -H "Content-Type: application/json" \
     -d '{"subject": "Quarterly update", "body": "...", "sender_email": "me@x.com"}'
```

| Endpoint | Method | Purpose |
|---|---|---|
| `/api/v1/contacts` | GET, POST | List or add contacts |
| `/api/v1/campaigns` | GET | Campaigns with statistics |
| `/api/v1/campaigns/<id>` | GET | One campaign, including A/B breakdown |
| `/api/v1/preflight` | POST | Score a draft without saving it |

Keys are stored as HMAC digests, never in plain text.

---

## Testing

```bash
make test
```

43 tests. The campaign tests do **not** mock the transport — they run the
real worker against the dry-run transport, which writes real RFC-822
files, so the exercised path is the production path right up to the
socket.

Coverage includes: address grading, preflight scoring bounds, sandbox
escape attempts, token forgery and cross-purpose replay, double-counted
opens, A/B split and winner promotion, suppression mid-run, follow-up
targeting, attachment path traversal, CSRF rejection, login rate limiting,
and cross-account isolation.

---

## Security

- Passwords hashed with Werkzeug's PBKDF2; never stored in plain text
- Provider credentials encrypted at rest with Fernet
- Tracking tokens signed and **purpose-bound** by salt
- CSRF token verified on every POST
- Uploaded filenames passed through `secure_filename`, with a
  traversal test
- Login rate limited per address
- Merge tags rendered in a sandbox with no attribute or global access
- Every query scoped by `user_id`; ownership checked before rendering

**Not production-ready without:** email verification on signup, a
password reset flow, a shared rate-limit store for multi-process
deployments, and Postgres if concurrency goes beyond a handful of writers.

---

## What's next

Deliberately not built, because each needs live credentials or would
roughly double the surface area:

- **IMAP bounce and reply ingestion.** Poll the sender's mailbox for
  `mailer-daemon` messages, parse the SMTP status, and classify human
  replies into interested / not interested / out-of-office / unsubscribe.
  The suppression and event tables already model this; only the poller is
  missing.
- **Semantic contact search.** Embed the enrichment blob and query with
  natural language ("fintech companies in Europe") over `sqlite-vec`.
- **Visual sequence builder.** The engine already runs one conditional
  follow-up step; generalising it to branching flows is a UI problem more
  than an engine one.
