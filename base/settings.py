from pathlib import Path
from dotenv import load_dotenv
import os

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(os.path.join(BASE_DIR, ".env"))

# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/4.1/howto/deployment/checklist/

SECRET_KEY = os.getenv("SECRET_KEY")

DEBUG = os.getenv("DEBUG") == "true"

ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

EXTERNAL_HOSTNAME = os.environ.get('EXTERNAL_HOSTNAME')
if EXTERNAL_HOSTNAME:
    ALLOWED_HOSTS.append(EXTERNAL_HOSTNAME)

EXTERNAL_HOSTNAME = os.environ.get('EXTERNAL_APINAME')
if EXTERNAL_HOSTNAME:
    ALLOWED_HOSTS.append(EXTERNAL_HOSTNAME)

# Only the portfolio itself may call this API from a browser. Extra origins
# (a preview deploy, say) can be added as a comma-separated env value.
CORS_ALLOWED_ORIGINS = [
    "https://aghoghomena.com",
    "https://www.aghoghomena.com",
] + [o.strip() for o in os.getenv("CORS_EXTRA_ORIGINS", "").split(",") if o.strip()]
if DEBUG:
    CORS_ALLOWED_ORIGINS += ["http://localhost:3000", "http://127.0.0.1:3000"]

# Application definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'django_filters',
    'corsheaders',
    'contact.apps.ContactConfig',
    'account.apps.AccountConfig',
    'project.apps.ProjectConfig',
    'about.apps.AboutConfig',
    'assistant.apps.AssistantConfig',
    'command.apps.CommandConfig',
    'analytics.apps.AnalyticsConfig',
    'gdstorage',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    "whitenoise.middleware.WhiteNoiseMiddleware",
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'base.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'base.wsgi.application'


# Database
# https://docs.djangoproject.com/en/4.1/ref/settings/#databases

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.getenv("DATABASE_NAME"),
        'PORT': os.getenv("DATABASE_PORT"),
        'USER': os.getenv("DATABASE_USER"),
        'PASSWORD': os.getenv("DATABASE_PASSWORD"),
        'HOST': os.getenv("DATABASE_HOST")
    }
}

# Email settings
EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = os.getenv("EMAIL_HOST")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_USE_TLS = True
EMAIL_HOST_USER = os.getenv("EMAIL_USERNAME")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_PASSWORD")
# A stalled mail server must not hold the contact request until gunicorn
# kills the worker.
EMAIL_TIMEOUT = 10

# Password validators
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'UTC'

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
STATIC_URL = 'static/'

STATIC_ROOT = os.path.join(BASE_DIR, "staticfiles")
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Default primary key field type
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

AUTH_USER_MODEL = "account.User"

MEDIA_ROOT = BASE_DIR/"media"
MEDIA_URL = "media/"

REST_FRAMEWORK = {
    'DEFAULT_THROTTLE_RATES': {
        'contact-message': '10/day'
    },
    # The browsable HTML API is for local work only. In production every
    # client gets JSON, whatever its Accept header asks for.
    'DEFAULT_RENDERER_CLASSES': (
        ['rest_framework.renderers.JSONRenderer']
        + (['rest_framework.renderers.BrowsableAPIRenderer'] if DEBUG else [])
    ),
    **({} if DEBUG else {
        'DEFAULT_CONTENT_NEGOTIATION_CLASS': 'base.negotiation.AlwaysJSON',
    }),
}

# Throttle counts live in files so every gunicorn worker sees the same
# count (the in-memory default is per process). The cap is high enough that
# a burst from many addresses can't push older counts out.
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.filebased.FileBasedCache',
        'LOCATION': os.getenv("CACHE_DIR", "/tmp/portfolio-cache"),
        'OPTIONS': {'MAX_ENTRIES': 20000},
    },
    # The site assistant's rate limit counters. A database table (made by
    # `manage.py createcachetable`) is shared by every worker and survives
    # a redeploy.
    'assistant': {
        'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
        'LOCATION': 'assistant_cache_table',
        'OPTIONS': {'MAX_ENTRIES': 20000},
    },
    # The daily token budget gets a table of its own, so a flood of
    # per-visitor keys can never cull it and reset the day's spend.
    'assistant_budget': {
        'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
        'LOCATION': 'assistant_budget_table',
    },
    # Google Drive links of the stored images (base/drive_links.py). Kept in
    # a table with no expiry, so a redeploy does not look them all up again.
    'drive_links': {
        'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
        'LOCATION': 'drive_link_table',
        'TIMEOUT': None,
        'OPTIONS': {'MAX_ENTRIES': 20000},
    },
}

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {'console': {'class': 'logging.StreamHandler'}},
    'root': {'handlers': ['console'], 'level': 'WARNING'},
}

# Production sits behind Cloudflare and nginx, which terminate TLS.
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    # Cloudflare already sends plain-HTTP visitors to HTTPS, and nginx only
    # listens on 443. Redirecting again here would loop if nginx ever stops
    # passing X-Forwarded-Proto. The preload list is a separate decision.
    SILENCED_SYSTEM_CHECKS = ["security.W008", "security.W021"]

# GOOLGE DRIVE SETTINGS
GOOGLE_DRIVE_STORAGE_JSON_KEY_FILE = None
GOOGLE_DRIVE_STORAGE_MEDIA_ROOT = "/media/"
CSRF_TRUSTED_ORIGINS = ['https://api.aghoghomena.com']

# Site assistant (retrieval-grounded chat)
# "gateway" (the llm-gateway sidecar), "gemini" (in-process SDK, not
# installed in this image) or "fake" (deterministic, offline). Left empty,
# the gateway is used when the provider's key is set; without a key the
# endpoint answers 503 and the rest of the API is unaffected.
ASSISTANT_LLM = os.getenv("ASSISTANT_LLM", "")
# Which provider the gateway calls: "gemini" or "openai". The gateway reads
# the same variable. Vectors from different embedding models cannot be
# compared, so after a switch run `manage.py ingest_site --reembed`.
ASSISTANT_PROVIDER = os.getenv("ASSISTANT_PROVIDER", "").strip().lower() or "gemini"
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
# The chosen provider's key; empty for an unknown provider, so a typo turns
# the assistant off and leaves the rest of the API running.
ASSISTANT_API_KEY = {"gemini": GOOGLE_API_KEY, "openai": OPENAI_API_KEY}.get(
    ASSISTANT_PROVIDER, ""
)
# Internal-only address of the llm-gateway sidecar (compose service name).
ASSISTANT_LLM_GATEWAY_URL = os.getenv(
    "ASSISTANT_LLM_GATEWAY_URL", "http://llm-gateway:8800"
)

# Logical to concrete model ids. Confirm against the live catalogue with
# `manage.py assistant_models` and re-pin via env. As of 2026-05 the
# gemini-2.0 line returns 404 for new keys; gemini-2.5-flash-lite is the
# cheapest tier that streams and reports token usage.
#
# Both embedding models are natively 3072 wide. 768 is requested so the
# pgvector HNSW index stays valid (it caps at 2000 dimensions).
_ASSISTANT_MODELS = {
    # chat and classifier, embeddings, $ per million tokens in and out
    "gemini": ("gemini-2.5-flash-lite", "gemini-embedding-001", "0.10", "0.40"),
    "openai": ("gpt-6-luna", "text-embedding-3-large", "0.10", "0.50"),
}
_CHAT, _EMBED, _PRICE_IN, _PRICE_OUT = _ASSISTANT_MODELS.get(
    ASSISTANT_PROVIDER, _ASSISTANT_MODELS["gemini"]
)
ASSISTANT_MODEL_CHAT = os.getenv("ASSISTANT_MODEL_CHAT") or _CHAT
ASSISTANT_MODEL_CLASSIFIER = os.getenv("ASSISTANT_MODEL_CLASSIFIER") or _CHAT
ASSISTANT_MODEL_EMBED = os.getenv("ASSISTANT_MODEL_EMBED") or _EMBED
# Must match the pgvector column width (assistant.models.EMBED_DIM). The
# `assistant_models` command fails loudly if the live model disagrees.
ASSISTANT_EMBED_DIM = int(os.getenv("ASSISTANT_EMBED_DIM", "768"))

ASSISTANT_ENABLED = os.getenv("ASSISTANT_ENABLED", "true") == "true"
ASSISTANT_USE_CLASSIFIER = os.getenv(
    "ASSISTANT_USE_CLASSIFIER", "true"
) == "true"
ASSISTANT_MAX_INPUT_CHARS = int(os.getenv("ASSISTANT_MAX_INPUT_CHARS", "2000"))
ASSISTANT_MAX_OUTPUT_TOKENS = int(
    os.getenv("ASSISTANT_MAX_OUTPUT_TOKENS", "1024")
)
ASSISTANT_HISTORY_TURNS = int(os.getenv("ASSISTANT_HISTORY_TURNS", "10"))
# Passages sent to the model, and the most of them from any one page.
ASSISTANT_RETRIEVAL_K = int(os.getenv("ASSISTANT_RETRIEVAL_K", "16"))
ASSISTANT_RETRIEVAL_PER_SOURCE = int(
    os.getenv("ASSISTANT_RETRIEVAL_PER_SOURCE", "3")
)
ASSISTANT_RETENTION_DAYS = int(os.getenv("ASSISTANT_RETENTION_DAYS", "90"))
ASSISTANT_RATE_BURST = os.getenv("ASSISTANT_RATE_BURST", "15/min")
ASSISTANT_RATE_DAILY = os.getenv("ASSISTANT_RATE_DAILY", "200/day")
ASSISTANT_DAILY_TOKEN_BUDGET = int(
    os.getenv("ASSISTANT_DAILY_TOKEN_BUDGET", "3000000")
)
# Local evaluation only: stream the retrieved passages as a "context"
# frame so the eval judge grades against exactly what the model saw. The
# view ignores it (and logs a warning) unless DEBUG is also on.
ASSISTANT_EVAL_FRAMES = os.getenv("ASSISTANT_EVAL_FRAMES", "false") == "true"
# Words the assistant's index replaces before chunking, comma separated (an
# employer's internal names). Set on the server only; empty means none.
ASSISTANT_SCRUB_TERMS = [t.strip() for t in os.getenv("ASSISTANT_SCRUB_TERMS", "").split(",") if t.strip()]
ASSISTANT_SCRUB_REPLACEMENT = os.getenv("ASSISTANT_SCRUB_REPLACEMENT", "the agentic desktop app")
# Dollars per million chat tokens, for the console's cost estimate only.
# Defaults: the provider's list prices, in _ASSISTANT_MODELS above.
ASSISTANT_PRICE_INPUT_PER_MTOK = float(os.getenv("ASSISTANT_PRICE_INPUT_PER_MTOK") or _PRICE_IN)
ASSISTANT_PRICE_OUTPUT_PER_MTOK = float(os.getenv("ASSISTANT_PRICE_OUTPUT_PER_MTOK") or _PRICE_OUT)

# Tracing (assistant/tracing.py). Spans go out over OTLP/HTTP only when
# OTEL_EXPORTER_OTLP_ENDPOINT or OTEL_EXPORTER_OTLP_TRACES_ENDPOINT is set;
# ASSISTANT_TRACING=false turns them off even then.
ASSISTANT_TRACING = os.getenv("ASSISTANT_TRACING", "true") == "true"
# full, redacted or off. Empty means full with DEBUG on, redacted otherwise.
ASSISTANT_TRACE_CONTENT = os.getenv("ASSISTANT_TRACE_CONTENT", "")
# Longest visitor text or answer a redacted span keeps.
ASSISTANT_TRACE_MAX_CHARS = int(os.getenv("ASSISTANT_TRACE_MAX_CHARS", "500"))
# Phoenix project the spans land in. The gateway reads the same variable.
ASSISTANT_TRACE_PROJECT = os.getenv("ASSISTANT_TRACE_PROJECT", "site-assistant")

# Owner console (command/). Cloudflare Access signs every request; these
# say which team and application the token must come from. With either
# left empty the console answers 503 instead of opening up.
CF_ACCESS_TEAM_DOMAIN = os.getenv("CF_ACCESS_TEAM_DOMAIN", "")
CF_ACCESS_AUD = os.getenv("CF_ACCESS_AUD", "")
# Local development without Cloudflare: act as this account. Ignored unless
# DEBUG is on.
COMMAND_DEV_EMAIL = os.getenv("COMMAND_DEV_EMAIL", "")
# Where the console asks the public site to rebuild a page after an edit.
SITE_REVALIDATE_URL = os.getenv("SITE_REVALIDATE_URL", "")
SITE_REVALIDATE_SECRET = os.getenv("SITE_REVALIDATE_SECRET", "")

# Click heatmap (analytics/). Anonymous clicks from the public site.
ANALYTICS_CLICKS_ENABLED = os.getenv("ANALYTICS_CLICKS_ENABLED", "true") == "true"
ANALYTICS_CLICK_RATE = int(os.getenv("ANALYTICS_CLICK_RATE", "120"))  # batches per IP per hour
ANALYTICS_RETENTION_DAYS = int(os.getenv("ANALYTICS_RETENTION_DAYS", "90"))

# Health page (command/health.py). The public hostnames whose HTTPS
# certificates are checked, and the addresses of the Phoenix and
# Umami services (docker-compose service names). These addresses never
# appear in the page; it only says whether each one answered.
HEALTH_CERT_HOSTS = [
    h.strip()
    for h in (
        os.getenv("HEALTH_CERT_HOSTS")
        or "www.aghoghomena.com,api.aghoghomena.com,command.aghoghomena.com,"
        "board.aghoghomena.com,stats.aghoghomena.com"
    ).split(",")
    if h.strip()
]
# Phoenix is not running, so it has no default and its check is left out.
HEALTH_PHOENIX_URL = os.getenv("HEALTH_PHOENIX_URL", "")
# Umami runs on its own server, so it is asked at its public address.
HEALTH_UMAMI_URL = os.getenv("HEALTH_UMAMI_URL", "https://stats.aghoghomena.com/api/heartbeat")
# Mail the owner (PERSONAL_EMAIL) when an hourly sample finds that a check
# started or stopped failing.
HEALTH_ALERT_EMAILS = os.getenv("HEALTH_ALERT_EMAILS", "false") == "true"
# Written into .env by scripts/start_new_container.sh on every deploy.
DEPLOYED_AT = os.getenv("DEPLOYED_AT", "")
DEPLOY_REVISION = os.getenv("DEPLOY_REVISION", "")
