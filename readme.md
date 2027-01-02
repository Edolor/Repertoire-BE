
# Portfolio Backend

This repository contains the backend code for my portfolio, built using **Django** and **PostgreSQL**. The project includes APIs for handling various functionalities, and it is designed to run within a Dockerized environment, making it easy to deploy and scale.

## Table of Contents
- [Project Overview](#project-overview)
- [Technologies](#technologies)
- [Setup Instructions](#setup-instructions)
  - [Docker Setup](#docker-setup)
  - [Local Development Setup](#local-development-setup)
  - [Production Setup](#production-setup)
- [Environment Variables](#environment-variables)
- [API Rate Limiting](#api-rate-limiting)
- [Static and Media Files](#static-and-media-files)
- [Deployment](#deployment)
- [Restoring from a backup](#restoring-from-a-backup)
- [Contributing](#contributing)

## Project Overview

This project serves as the backend for my portfolio website. It includes features like contact forms, authentication, project management, and more, powered by **Django** and **Django REST Framework**.

The backend is designed to:
- Serve dynamic content via APIs.
- Handle user authentication and management.
- Store and serve static and media files.
- Integrate with Google Drive for file storage.

### Features
- API Rate Limiting
- Cross-Origin Resource Sharing (CORS) support
- PostgreSQL database integration
- File storage with Google Drive
- Dockerized for easy setup and deployment

## Technologies
- **Django** (Backend Framework)
- **Django REST Framework** (API Framework)
- **PostgreSQL** (Database)
- **Docker** (Containerization)
- **Gunicorn** (WSGI server)
- **Caddy** (Reverse Proxy and TLS)
- **CORS Headers** (Cross-origin support)
- **Whitenoise** (Static File Management)
- **Google Drive API** (File Storage)

## Setup Instructions

### Docker Setup
1. Clone the repository:

   ```bash
   git clone https://github.com/Edolor/Repertoire-BE
   cd Repertoire-BE
   ```

2. Create a `.env` file (see [Environment Variables](#environment-variables)).

3. Start the API, the model gateway and PostgreSQL:

   ```bash
   docker compose up --build
   ```

The API is then at `http://127.0.0.1:8000`. In Docker, `DATABASE_HOST` is `database`.

### Local Development Setup
For local development without Docker, you can set up the backend by following these steps:

1. Clone the repository:

   ```bash
   git clone https://github.com/Edolor/Repertoire-BE
   cd Repertoire-BE
   ```

2. Create and activate a virtual environment:

   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows, use venv\Scripts\Activate
   ```

3. Install the dependencies:

   ```bash
   pip install -r requirements.txt
   ```

4. Create a `.env` file and add the necessary environment variables (refer to [Environment Variables](#environment-variables)).

5. Run migrations and start the server:

   ```bash
   python manage.py migrate
   python manage.py runserver
   ```

   Your local backend will now be accessible at `http://127.0.0.1:8000`.

### Production Setup
Production runs from prebuilt images with `deploy/droplet/compose.yml`, behind Caddy and Cloudflare. See [Deployment](#deployment).

## Environment Variables

The backend relies on the following environment variables that should be added to your `.env` file:

```env
SECRET_KEY=your-secret-key
DEBUG=true
DATABASE_NAME=your-db-name
DATABASE_PORT=5432
DATABASE_USER=your-db-user
DATABASE_PASSWORD=your-db-password
DATABASE_HOST=localhost
EXTERNAL_HOSTNAME=your-external-hostname
```

Make sure to replace the placeholder values with your actual credentials and configurations.

### Owner console

The console API under `/command/` answers only requests that carry a valid
Cloudflare Access token for an active staff user. With either Cloudflare
value empty it answers 503, so a missing setting fails closed.

```env
# Cloudflare Zero Trust > Access > Applications > the console app
CF_ACCESS_TEAM_DOMAIN=yourteam.cloudflareaccess.com
CF_ACCESS_AUD=the-application-audience-tag
# Where the console asks the public site to rebuild /about after an edit.
SITE_REVALIDATE_URL=https://www.aghoghomena.com/api/revalidate
# The same value as REVALIDATE_SECRET in the site's Vercel settings.
SITE_REVALIDATE_SECRET=a-long-random-string
# Local development only: honoured only when DEBUG=true.
COMMAND_DEV_EMAIL=
# Dollars per million chat tokens, for the usage page's cost estimate.
# Left out, each provider's list prices are used.
# ASSISTANT_PRICE_INPUT_PER_MTOK=0.10
# ASSISTANT_PRICE_OUTPUT_PER_MTOK=0.40
```

The staff user is the account whose email signs in to Access. Create it
once with `python manage.py createsuperuser` inside the backend container.

#### Health

`GET /command/health/` answers whether the parts that fail quietly are fine.
Each check is `ok`, `warning` or `failing` with one plain sentence, and
`status` is the worst of them:

| Check | Warning | Failing |
| --- | --- | --- |
| API and database | slow (1 s or more) or migrations not applied | no answer |
| Last deploy | no deploy recorded | |
| Database backup | over 26 hours old, or never ran | over 50 hours old |
| HTTPS certificates | under 21 days left | under 7 days, invalid, or no answer |
| Nightly click purge | over 26 hours old, or never ran | |
| Assistant budget today | 80% of the daily token budget | 100% (the assistant is paused) |
| Umami | no address set | no answer within 2 seconds, or an error status |
| Phoenix (only with `HEALTH_PHOENIX_URL` set) | | no answer within 2 seconds, or an error status |

The certificate, Phoenix and Umami checks run side by side, time out after
2 seconds and are cached for a minute. Nothing in the answer names an
internal address or carries an error's text.

Two jobs report in when they finish well, with `python manage.py heartbeat
<name>`: `deploy/droplet/backup.sh` runs `heartbeat backup` once the dump has
been written and read back (a failure there never fails the backup), and
`purge_clicks` records itself. `deploy/droplet/deploy.sh` passes `DEPLOYED_AT`
and `DEPLOY_REVISION` to the backend on each deploy.

```env
HEALTH_CERT_HOSTS=               # comma separated; empty checks www, api, command, analytics and stats
HEALTH_PHOENIX_URL=              # e.g. http://phoenix:6006/healthz; empty leaves the check out
HEALTH_UMAMI_URL=https://stats.aghoghomena.com/api/heartbeat
```

`python manage.py sample_health` stores each check's answer once an hour, so
the page can show the last 30 days and since when something has been wrong.
It keeps 90 days. Add `?tz=America/Toronto` for days in that time zone instead
of UTC, each marked with the worst status it saw, even one left over from the
evening before. A check that starts or stops failing sends an alert (see
[Alerts](#alerts)). A day with no sample stays `none`. `GET /command/usage/` takes
the same `tz`; its token budget and rate-limit counts stay on UTC days.

### Contact messages

`contact/spam.py` marks sales pitches (SEO, guest posts, traffic, domain
renewals) as they arrive. They go to the console's spam box without an
alert; every other message is sent to the owner's phone in full. A deleted
message waits in the bin, and `python manage.py purge_contacts` deletes it for
good after 30 days. The nightly and hourly jobs are in
`deploy/droplet/repertoire.cron`.

### Alerts

New contact messages and health changes go to the owner's phone through a
private [ntfy](https://ntfy.sh) server (the `ntfy` service in
`deploy/droplet/compose.yml`, at `alerts.aghoghomena.com`). Nobody can read or
post without a login. Without all three settings nothing is sent, and a failed
alert never affects the message or the health sample it is about.

```env
NTFY_URL=http://ntfy
NTFY_TOPIC=site
NTFY_TOKEN=            # written by deploy/droplet/alerts.sh
```

`deploy/droplet/alerts.sh` makes the two logins: one for the phone, which can
only read, with a password typed in when asked, and one for the API, which can
only post. In the ntfy app, add the server `https://alerts.aghoghomena.com`
with the phone login and subscribe to `site`.

### Site analytics

Two parts, both shown in the owner console:

- **Umami** (its own stack on the same server) counts visits, pages, referrers, countries
  and devices without cookies. The site loads its tracker from
  `stats.aghoghomena.com`; the dashboard is at `board.aghoghomena.com`
  behind Cloudflare Access.
- **Click heatmap** (the `analytics` app). The site posts anonymous click
  positions to `POST /analytics/clicks/`: no IP, no visitor id, no text,
  only the page path, the window width bucket, the click position and the
  tag clicked. The console draws them over the page. `python manage.py
  purge_clicks` deletes old clicks, nightly at 03:30 UTC.

```env
ANALYTICS_CLICKS_ENABLED=true
ANALYTICS_CLICK_RATE=120        # click batches per IP per hour
ANALYTICS_RETENTION_DAYS=90     # what purge_clicks keeps
```

### Site assistant

`POST /assistant/message/` answers questions about the portfolio from site content stored in pgvector, and streams the reply as server-sent events. The model SDKs (Gemini and OpenAI) run in their own container, `llm-gateway`, which the backend reaches over the internal network.

```env
ASSISTANT_PROVIDER=gemini        # gemini or openai; read by the backend and llm-gateway
GOOGLE_API_KEY=your-gemini-key   # needed for gemini
OPENAI_API_KEY=your-openai-key   # needed for openai
ASSISTANT_ENABLED=true           # false pauses the endpoint (503)
ASSISTANT_LLM=                   # empty: gateway when a key is set; "fake" for offline work
```

Without the chosen provider's key (and without `ASSISTANT_LLM=fake`) the endpoint returns `503 {"error": "assistant_unavailable"}` and the rest of the API is unaffected. Other knobs (models, rate limits, daily token budget, retention) are in `base/settings.py`.

Each reply's frames are listed at the top of `assistant/views.py`. Before the answer text, a `{"sources": [{"title": "...", "url": "..."}]}` frame lists the pages the answer drew on, in retrieval order: at most four, one per URL, and only `https` links on aghoghomena.com, www.aghoghomena.com or room.aghoghomena.com. The frame is left out when no link qualifies, and refused messages never carry one.

Load site content with `python manage.py ingest_site` (add `--dry-run` to see what would change). It reads three published sources and nothing from the database, so work taken off the site leaves the assistant too:

1. The pages listed in https://aghoghomena.com/sitemap.xml.
2. The résumé PDF at https://www.aghoghomena.com/AkasukpeAghoghomena-Resume.pdf.
3. The reading-room cards at https://room.aghoghomena.com/cards.json (`{"version": 1, "cards": [{"url", "title", "text"}]}`). Cards whose URL is not on room.aghoghomena.com are skipped, and any other version stops the run.

Everything is fetched before anything is written. If any source cannot be read, the command changes nothing and exits non-zero. Chunks from sources that no longer produce them are deleted on a full run and listed on a dry run.

Vectors from two embedding models cannot be compared, and a normal run (the console's included) skips unchanged chunks, so after a change search would keep working but return poor matches, with no error. To change the provider or the embedding model once content is loaded, edit `/opt/repertoire/.env` on the server and run `deploy/droplet/deploy.sh --force` after steps 1 and 3; a plain `restart` keeps the old settings:

1. Set `ASSISTANT_ENABLED=false`, the new `ASSISTANT_PROVIDER` and its key. Remove any `ASSISTANT_MODEL_*` and `ASSISTANT_PRICE_*` lines, which would override the new provider's defaults.
2. Run `python manage.py ingest_site --reembed`. If it stops part way, run it again.
3. Set `ASSISTANT_ENABLED=true`.

Going back works the same way. Do it before reverting to a version without `--reembed`.

Check the configured models with `python manage.py assistant_models`, and remove old conversations with `python manage.py purge_conversations`.

### Assistant tracing

Each chat message can be traced with OpenTelemetry, using the OpenInference conventions that Arize Phoenix reads. One trace holds the request (`assistant.message`, with the conversation id as `session.id` and `assistant.outcome` saying how it ended), the rate limit, each input guard check, the classifier call, the query embedding, retrieval with the documents it found, the model stream with token counts and time to first token, and the output guard with what it blocked and why. The gateway's `/embed`, `/stream` and `/models` spans join the same trace through the `traceparent` header the backend sends.

Tracing is off unless an OTLP endpoint is set. Spans are sent over OTLP/HTTP (protobuf) in the background, one attempt per batch with a 3 second timeout, so a collector that is slow or down never changes a response.

```env
OTEL_EXPORTER_OTLP_ENDPOINT=http://phoenix:6006   # /v1/traces is added; or set OTEL_EXPORTER_OTLP_TRACES_ENDPOINT to the full URL
OTEL_EXPORTER_OTLP_HEADERS=                       # e.g. Authorization=Bearer%20<phoenix-api-key>, URL-encoded
ASSISTANT_TRACE_PROJECT=site-assistant            # Phoenix project; use the same value for the backend and llm-gateway
ASSISTANT_TRACE_CONTENT=                          # full, redacted or off; empty means full with DEBUG on, redacted otherwise
ASSISTANT_TRACE_MAX_CHARS=500                     # longest visitor text or answer kept in redacted mode
ASSISTANT_TRACING=true                            # false turns tracing off even with an endpoint set
OTEL_SERVICE_NAME=                                # defaults to site-assistant-backend / site-assistant-gateway
```

`ASSISTANT_TRACE_CONTENT` decides what text leaves the process. `full` exports everything as typed. `redacted` passes visitor messages and model answers through the same PII redaction the guardrails use, caps them, and replaces prompts with their length and a hash. `off` exports no free text, only models, counts, scores, timings and outcomes. Retrieved passages are public site text and are exported in full unless the mode is `off`. The gateway records text only when its own `ASSISTANT_TRACE_CONTENT` is `full`, since it has no redactor.

Phoenix is not part of the production stack. To use one, set these, and add their names to `GATEWAY` in `deploy/droplet/settings.py` so the gateway gets them too:

```env
OTEL_EXPORTER_OTLP_ENDPOINT=http://phoenix:6006
OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20<phoenix-api-key>
ASSISTANT_TRACE_PROJECT=site-assistant
```

Phoenix takes traces without a key only when its authentication is off. With authentication on, it answers 401 until the header carries an API key created in its settings, and the spans are dropped. Use the HTTP port (6006), not the gRPC one (4317): only the HTTP exporter is installed, which keeps grpcio out of both images.

## API Rate Limiting

This project implements API rate limiting for specific endpoints, such as the contact form submission. The rate limit is configured using Django REST Framework's throttle settings.

```python
REST_FRAMEWORK = {
    'DEFAULT_THROTTLE_RATES': {
        'contact-message': '10/day',
    },
}
```

This configuration ensures that users can only send 10 messages per day via the contact form.

## Static and Media Files

### Static Files

Static files (CSS, JavaScript, images) are handled by **Whitenoise** and are served by the app itself.

- **STATIC_URL**: `static/`
- **STATIC_ROOT**: `/path/to/staticfiles`

### Media Files

Uploaded media files are stored in the `/media/` directory.

- **MEDIA_URL**: `media/`
- **MEDIA_ROOT**: `/path/to/media`

These files are managed within Docker volumes, ensuring persistence across container restarts.

## Deployment

A push to `master` deploys itself:

1. GitHub Actions (`.github/workflows/deploy.yml`) runs the tests, builds both images, pushes them to GitHub's container registry, and moves the `live` branch to that commit.
2. Every two minutes the server checks `live` and runs `deploy/droplet/deploy.sh`. It starts the new images and asks the API for a page. If that fails, it puts the previous version back.

A failing test stops the deploy. GitHub holds no password or key for the server.

| File in `deploy/droplet` | What it does |
| --- | --- |
| `compose.yml` | the API, the model gateway, PostgreSQL and ntfy |
| `deploy.sh` | applies a new version, or restores the last one |
| `settings.py` | turns `/opt/repertoire/.env` into the files Docker reads |
| `caddy/api.caddy` | serves the API and ntfy, to Cloudflare only |
| `alerts.sh` | makes the ntfy logins |
| `edge/` | the Caddy shared with the other sites on the server |
| `backup.sh`, `repertoire.cron` | the nightly backup and the cleanup jobs |
| `setup.sh` | one-time server setup |

For a new server: clone this repository to `/opt/repertoire/repo`, put the settings in `/opt/repertoire/.env`, run `setup.sh`, start Caddy with `docker compose up -d` in `/opt/edge`, run `deploy.sh`, copy `repertoire.cron` to `/etc/cron.d/repertoire`, and enable `repertoire-deploy.timer`. Caddy's setup also expects the Umami stack's site files and certificates in `/opt/umami`.

To apply a settings change without new code, run `deploy.sh --force` on the server.

## Backups

`deploy/droplet/backup.sh` runs every night. It puts the site's database, the Umami database and the private settings into one file, encrypts it with [age](https://age-encryption.org), and stores it in the `Site backups` folder of the Google Drive account the site's images use, for 30 days. If it fails, the owner's phone gets an alert. The site's database is also kept in `/opt/repertoire/backups` for 14 days.

The server has only the public half of the key, in `/opt/repertoire/backup.pub`, which can lock a backup but not open one. `age-keygen` makes the pair. Keep the private half away from the server: without it, no backup can be opened.

```bash
# Once: let your own Google account see the folder. Prints its link.
docker exec repertoire-backend-1 python manage.py upload_backup --share you@example.com
```

To open a backup downloaded from Drive, on your own computer:

```bash
age -d -i <private key file> <date>.tar.age | tar -x
```

That gives `site.dump`, `umami.dump`, `site.env`, `umami.env` and `umami-certs`. To put the site's database back, copy `site.dump` to the server and run:

```bash
docker stop repertoire-backend-1
docker exec -i repertoire-database-1 sh -c \
  'pg_restore -U "$DATABASE_USER" -d "$DATABASE_NAME" --clean --if-exists --no-owner' <site.dump
docker start repertoire-backend-1
```

This replaces everything in the database with what was there when the backup was made. On a new server, `site.env` becomes `/opt/repertoire/.env` without its three `NTFY_` lines, and `alerts.sh` makes new logins for the phone alerts. Opened backups hold password hashes, visitors' messages and keys, so delete them when you are done.

Rolling back the console's two migrations (`migrate command zero` and `migrate contact 0001`) deletes every message's read flag and the whole console audit log, so run `backup.sh` first if you want them back.

## Contributing

Contributions are welcome! Please fork this repository, make your changes, and submit a pull request.