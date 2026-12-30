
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
- **Nginx** (Reverse Proxy and SSL)
- **CORS Headers** (Cross-origin support)
- **Whitenoise** (Static File Management)
- **Google Drive API** (File Storage)

## Setup Instructions

### Docker Setup
To get started with Docker, clone the repository and use the provided `docker-compose` files to set up the backend, Nginx, and PostgreSQL services.

1. Clone the repository:

   ```bash
   git clone https://github.com/Edolor/Repertoire-BE
   cd Repertoire-BE
   ```

2. Build and start the containers:

   ```bash
   docker-compose -f docker-compose.prod.yml up --build
   ```

   This command will:
   - Build the backend container using the production Dockerfile (`Dockerfile.prod`).
   - Set up the PostgreSQL database container.
   - Configure Nginx as a reverse proxy for HTTPS traffic.

3. Once the containers are running, the backend will be available at `https://yourdomain.com` (assuming you have configured SSL).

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
For production, you'll need to configure Docker and deploy the backend on a server or cloud provider (e.g., AWS EC2).

1. Use `docker-compose.prod.yml` to build and run the containers:

   ```bash
   docker-compose -f docker-compose.prod.yml up --build
   ```

2. Make sure the `.env` file is included, and configure SSL certificates for Nginx.

3. Ensure that the environment variables are set up correctly for production (see [Environment Variables](#environment-variables)).

4. The backend will be accessible over HTTPS, and Nginx will manage the reverse proxy and SSL encryption.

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
EMAIL_HOST=smtp.gmail.com
EMAIL_USERNAME=your-email@gmail.com
EMAIL_PASSWORD=your-email-password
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
<name>`: `scripts/dump_to_s3.sh` runs `heartbeat backup` after a successful
upload (a failure there never fails the backup), and `purge_clicks` records
itself. `scripts/start_new_container.sh` writes `DEPLOYED_AT` and
`DEPLOY_REVISION` into `.env` on each deploy.

```env
HEALTH_CERT_HOSTS=               # comma separated; empty checks www, api, command, analytics and stats
HEALTH_ALERT_EMAILS=false        # true mails the owner when a check starts or stops failing
HEALTH_PHOENIX_URL=              # e.g. http://phoenix:6006/healthz; empty leaves the check out
HEALTH_UMAMI_URL=https://stats.aghoghomena.com/api/heartbeat
```

`python manage.py sample_health` stores each check's answer once an hour, so
the page can show the last 30 days and since when something has been wrong.
It keeps 90 days. Add `?tz=America/Toronto` for days in that time zone instead
of UTC, each marked with the worst status it saw, even one left over from the
evening before. A day with no sample stays `none`. `GET /command/usage/` takes
the same `tz`; its token budget and rate-limit counts stay on UTC days.

### Contact messages

`contact/spam.py` marks sales pitches (SEO, guest posts, traffic, domain
renewals) as they arrive. They go to the console's spam box and get no
automatic reply; the owner is still mailed about every message. A deleted
message waits in the bin, and `python manage.py purge_contacts` deletes it for
good after 30 days. `scripts/install_docker.sh` installs the nightly and hourly
jobs.

### Site analytics

Two parts, both shown in the owner console:

- **Umami** (the `umami` service) counts visits, pages, referrers, countries
  and devices without cookies. The site loads its tracker from
  `stats.aghoghomena.com`; the dashboard is at `analytics.aghoghomena.com`
  behind Cloudflare Access (`deploy/nginx/analytics.conf`).
- **Click heatmap** (the `analytics` app). The site posts anonymous click
  positions to `POST /analytics/clicks/`: no IP, no visitor id, no text,
  only the page path, the window width bucket, the click position and the
  tag clicked. The console draws them over the page. `python manage.py
  purge_clicks` deletes old clicks; `scripts/install_docker.sh` installs a
  cron entry that runs it nightly at 03:30.

```env
UMAMI_APP_SECRET=a-long-random-string
# Required. The full URL, password percent-encoded if needed:
# postgresql://<user>:<password>@database:5432/<db name>?schema=umami
UMAMI_DATABASE_URL=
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

Vectors from two embedding models cannot be compared, and a normal run (the console's included) skips unchanged chunks, so after a change search would keep working but return poor matches, with no error. To change the provider or the embedding model once content is loaded, make the edits in Parameter Store (each deploy rewrites `.env` from it) and redeploy after steps 1 and 3; a plain `restart` keeps the old settings:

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

Phoenix runs as the `phoenix` service in `docker-compose.prod.yml` (pinned image, `phoenix-data` volume, no public port). nginx serves it at `traces.aghoghomena.com` with the block in `deploy/nginx/traces.conf`, behind Cloudflare Access. Its own sign-in is on (`PHOENIX_ENABLE_AUTH`, default true), which needs `PHOENIX_SECRET` (a random string of 32 characters or more) in `.env`; without it the container does not start and traces are dropped. Point both services at it: In `docker-compose.prod.yml` both services read these from `.env`: the backend through `env_file`, the gateway through the variables named under its `environment`:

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

Static files (CSS, JavaScript, images) are handled by **Whitenoise** and are served by Nginx in production.

- **STATIC_URL**: `static/`
- **STATIC_ROOT**: `/path/to/staticfiles`

### Media Files

Uploaded media files are stored in the `/media/` directory.

- **MEDIA_URL**: `media/`
- **MEDIA_ROOT**: `/path/to/media`

These files are managed within Docker volumes, ensuring persistence across container restarts.

## Deployment

To deploy the backend using AWS or another cloud provider, follow these steps:

1. Set up a cloud server (e.g., EC2).
2. SSH into the server and clone the repository.
3. Install Docker and Docker Compose.
4. Set up environment variables and SSL certificates.
5. Run the application using `docker-compose.prod.yml` as described in [Production Setup](#production-setup).

## Restoring from a backup

`scripts/dump_to_s3.sh` writes a JSON dump of the database to `s3://menaportfolio/database/db_backup.json`, overwriting the same key each time, so that file is always the latest dump. `backup.json` next to it is an older initial snapshot. Either is a backup only: starting the containers runs migrations and never loads them. To restore, load the dump by hand on the server:

```bash
aws s3 cp s3://menaportfolio/database/db_backup.json /tmp/restore.json
sudo docker cp /tmp/restore.json app_backend_1:/home/app/web/restore.json
sudo docker exec -i app_backend_1 python manage.py loaddata restore.json
sudo docker exec -i app_backend_1 rm restore.json
rm /tmp/restore.json
```

Download it outside the app directory so it never ends up in a build, and delete both copies afterwards: the dump holds password hashes and contact emails. `loaddata` overwrites every row that has the same id as one in the dump; rows the dump does not contain are left as they are. The assistant's tables are not in the dump, so run `python manage.py ingest_site` afterwards to bring its documents back.

Rolling back the console's two migrations (`migrate command zero` and `migrate contact 0001`) deletes every message's read flag and the whole console audit log, so take a dump first if you want them back.

## Contributing

Contributions are welcome! Please fork this repository, make your changes, and submit a pull request.