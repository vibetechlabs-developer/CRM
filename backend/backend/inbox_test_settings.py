"""Isolated settings for the WhatsApp integration tests."""
from .settings import *

DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
ALLOWED_HOSTS = ["testserver", "localhost"]
SECURE_SSL_REDIRECT = False
RATELIMIT_ENABLE = False
WA_INBOX_API_KEY = "test-api-key"
WA_WEBHOOK_SECRET = "test-webhook-secret"
WA_WEBHOOK_URL = "https://inbox.example.test/api/crm/events"

# Historical ticket migrations contain PostgreSQL-only sequence SQL.
# SQLite tests create the current ticket tables directly.
import os
if os.environ.get("INBOX_SQLITE_SYNC_TICKETS") == "1":
    MIGRATION_MODULES = {"tickets": None}
