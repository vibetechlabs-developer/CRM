"""
Strict Environment Allowlisting and Pre-Flight Sentinel for Insurance CRM.
Validates environment variables, database connections, storage, and mock routing.
Used by synthetic data seeding and teardown tools to ensure zero accidental production execution.
"""
import os
import sys
from pathlib import Path

# Ensure backend is on sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = BASE_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

STAGING_ENV_ALLOWLIST = {"staging", "loadtest"}
STAGING_HOST_ALLOWLIST = {"staging-db.crm.internal", "localhost", "127.0.0.1", "postgres-staging", "db"}
STAGING_DB_ALLOWLIST = {"crm_staging", "crm_loadtest", "crm_disposable_test", "crm_policy_db_test"}
SAFE_EMAIL_BACKENDS = {
    "django.core.mail.backends.locmem.EmailBackend",
    "django.core.mail.backends.dummy.EmailBackend",
}


def assert_safe_test_environment(allow_local_disposable=False):
    """
    Guarantees that script execution ONLY proceeds against verified, isolated staging or disposable environments.
    Aborts immediately via sys.exit(1) if any production indicator is present.
    """
    # 1. Environment Allowlist
    env = os.environ.get("DJANGO_ENV", "").strip().lower()
    if env not in STAGING_ENV_ALLOWLIST:
        if allow_local_disposable and env in {"local", "development"}:
            pass  # Allowed only under explicit flag
        else:
            print(f"\n[FATAL] DJANGO_ENV='{env}' is NOT in staging allowlist {STAGING_ENV_ALLOWLIST}.", file=sys.stderr)
            print("To run on local development, '--allow-local-disposable-db' is required.", file=sys.stderr)
            sys.exit(1)

    # 2. Django Settings Configuration Check (Before model imports)
    from django.conf import settings

    if getattr(settings, "IS_PRODUCTION", False):
        print("\n[FATAL] settings.IS_PRODUCTION is True! ABORTING.", file=sys.stderr)
        sys.exit(1)

    db_conf = settings.DATABASES.get("default", {})
    db_host = db_conf.get("HOST", "").strip().lower()
    db_name = db_conf.get("NAME", "").strip().lower()

    # Normalise empty string host to localhost
    if not db_host:
        db_host = "localhost"

    if db_host not in STAGING_HOST_ALLOWLIST:
        print(f"\n[FATAL] DB HOST '{db_host}' is not in approved staging allowlist: {STAGING_HOST_ALLOWLIST}", file=sys.stderr)
        sys.exit(1)

    if db_name not in STAGING_DB_ALLOWLIST:
        if allow_local_disposable and "test" in db_name:
            pass
        else:
            print(f"\n[FATAL] DB NAME '{db_name}' is not in approved staging allowlist: {STAGING_DB_ALLOWLIST}", file=sys.stderr)
            sys.exit(1)

    # 3. Storage Bucket Check
    s3_bucket = getattr(settings, "AWS_STORAGE_BUCKET_NAME", "") or ""
    if "prod" in s3_bucket.lower() or ("staging" not in s3_bucket.lower() and "test" not in s3_bucket.lower() and s3_bucket != ""):
        print(f"\n[FATAL] S3 Bucket '{s3_bucket}' violates staging naming policy. ABORTING.", file=sys.stderr)
        sys.exit(1)

    # 4. Outbound Notification Quarantine Check
    email_backend = getattr(settings, "EMAIL_BACKEND", "")
    if email_backend not in SAFE_EMAIL_BACKENDS:
        # If SMTP is configured, verify it points to internal mailpit/mock host
        email_host = getattr(settings, "EMAIL_HOST", "").strip().lower()
        if email_host not in {"mailpit", "localhost", "127.0.0.1"}:
            print(f"\n[FATAL] Insecure EMAIL_BACKEND '{email_backend}' (HOST='{email_host}'). Must use mock backend in {SAFE_EMAIL_BACKENDS} or local mailpit.", file=sys.stderr)
            sys.exit(1)

    whatsapp_url = getattr(settings, "WHATSAPP_API_BASE_URL", "")
    if "graph.facebook.com" in whatsapp_url:
        print(f"\n[FATAL] WHATSAPP_API_BASE_URL points to live Meta API! Must point to local mock.", file=sys.stderr)
        sys.exit(1)

    print(f"[SAFE-GATE-PASS] Validated environment: ENV='{env}', DB='{db_name}' on '{db_host}'. Storage & Outbound Notifications quarantined.")
