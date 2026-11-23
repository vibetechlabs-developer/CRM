import json
import sys
from unittest import mock
from django.test import SimpleTestCase, override_settings
from backend.settings import _env_bool
from whatsapp.services import (
    _get_whatsapp_api_base_url,
    send_whatsapp_message,
    send_whatsapp_template_message,
)


class RateLimitConfigurationTest(SimpleTestCase):
    """
    Verifies that rate limiting defaults to enabled (production-safe)
    and can only be disabled via explicit environment variable override.
    """

    def test_ratelimit_default_is_true(self):
        """Verify default behavior when environment variable is unset."""
        with mock.patch.dict("os.environ", {}, clear=True):
            val = _env_bool("DJANGO_RATELIMIT_ENABLE", default=True)
            self.assertTrue(val, "RATELIMIT_ENABLE must default to True when unset.")

    def test_ratelimit_explicit_disable_override(self):
        """Verify explicit falsy overrides ('false', '0', 'no', 'off')."""
        for falsy_val in ["false", "False", "0", "no", "off"]:
            with mock.patch.dict("os.environ", {"DJANGO_RATELIMIT_ENABLE": falsy_val}):
                val = _env_bool("DJANGO_RATELIMIT_ENABLE", default=True)
                self.assertFalse(val, f"DJANGO_RATELIMIT_ENABLE='{falsy_val}' must evaluate to False.")

    def test_ratelimit_explicit_enable(self):
        """Verify explicit truthy overrides ('true', '1', 'yes', 'on')."""
        for truthy_val in ["true", "True", "1", "yes", "on"]:
            with mock.patch.dict("os.environ", {"DJANGO_RATELIMIT_ENABLE": truthy_val}):
                val = _env_bool("DJANGO_RATELIMIT_ENABLE", default=True)
                self.assertTrue(val, f"DJANGO_RATELIMIT_ENABLE='{truthy_val}' must evaluate to True.")


class WhatsAppConfigurationTest(SimpleTestCase):
    """
    Verifies WhatsApp base URL resolution and mock isolation.
    Ensures Meta's official API is the default and isolated staging mock URLs are honored.
    """

    @override_settings(WHATSAPP_API_BASE_URL="https://graph.facebook.com")
    def test_default_meta_api_url(self):
        """Default configuration must target Meta Graph API."""
        self.assertEqual(_get_whatsapp_api_base_url(), "https://graph.facebook.com")

    @override_settings(WHATSAPP_API_BASE_URL="http://mock-whatsapp:8080")
    def test_staging_mock_endpoint_configured(self):
        """Staging mock URL must be respected when configured."""
        self.assertEqual(_get_whatsapp_api_base_url(), "http://mock-whatsapp:8080")

    @override_settings(WHATSAPP_API_BASE_URL="http://mock-whatsapp:8080/")
    def test_trailing_slash_normalization(self):
        """Trailing slashes must be stripped cleanly to prevent double slashes."""
        self.assertEqual(_get_whatsapp_api_base_url(), "http://mock-whatsapp:8080")

    @override_settings(WHATSAPP_API_BASE_URL="")
    def test_empty_setting_falls_back_to_meta_default(self):
        """Empty or blank setting must fall back to Meta default."""
        self.assertEqual(_get_whatsapp_api_base_url(), "https://graph.facebook.com")

    @override_settings(
        WHATSAPP_ACCESS_TOKEN="mock_token_123",
        WHATSAPP_PHONE_NUMBER_ID="1000123456",
        WHATSAPP_API_VERSION="v25.0",
        WHATSAPP_API_BASE_URL="http://mock-whatsapp:8080",
    )
    @mock.patch("urllib.request.urlopen")
    def test_send_whatsapp_message_targets_mock_url(self, mock_urlopen):
        """Verifies outgoing HTTP request targets the configured mock URL without external requests."""
        # Setup mock response
        mock_response = mock.MagicMock()
        mock_response.read.return_value = b'{"messages": [{"id": "mock_wamid_001"}]}'
        mock_urlopen.return_value.__enter__.return_value = mock_response

        res = send_whatsapp_message("15550100", "Hello Test")

        # Verify urlopen was called once
        self.assertTrue(mock_urlopen.called)
        req = mock_urlopen.call_args[0][0]
        expected_url = "http://mock-whatsapp:8080/v25.0/1000123456/messages"
        self.assertEqual(req.full_url, expected_url)
        self.assertEqual(res, {"messages": [{"id": "mock_wamid_001"}]})

    @override_settings(
        WHATSAPP_ACCESS_TOKEN="mock_token_123",
        WHATSAPP_PHONE_NUMBER_ID="1000123456",
        WHATSAPP_API_VERSION="v25.0",
        WHATSAPP_API_BASE_URL="http://mock-whatsapp:8080",
    )
    @mock.patch("urllib.request.urlopen")
    def test_send_whatsapp_template_targets_mock_url(self, mock_urlopen):
        """Verifies outgoing template message targets the configured mock URL without external requests."""
        mock_response = mock.MagicMock()
        mock_response.read.return_value = b'{"messages": [{"id": "mock_wamid_002"}]}'
        mock_urlopen.return_value.__enter__.return_value = mock_response

        res = send_whatsapp_template_message("15550100", "policy_renewal_template")

        self.assertTrue(mock_urlopen.called)
        req = mock_urlopen.call_args[0][0]
        expected_url = "http://mock-whatsapp:8080/v25.0/1000123456/messages"
        self.assertEqual(req.full_url, expected_url)
        self.assertEqual(res, {"messages": [{"id": "mock_wamid_002"}]})


import threading
from http.server import HTTPServer
import urllib.request
import urllib.parse
from pathlib import Path

# Add workspace root to sys.path for scripts and staging imports
WORKSPACE_ROOT = Path(__file__).resolve().parent.parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from staging.mock_whatsapp.server import MockWhatsAppHandler, CAPTURED_MESSAGES
from scripts.safety_guards import assert_safe_test_environment


class MockWhatsAppServerLiveTest(SimpleTestCase):
    """
    Spins up the mock WhatsApp server on an ephemeral loopback port and tests:
      1. Health probe
      2. Meta webhook GET verification handshake
      3. Meta POST message ingestion and response formatting
      4. Captured message inspection endpoint
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.server = HTTPServer(("127.0.0.1", 0), MockWhatsAppHandler)
        cls.port = cls.server.server_port
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        super().tearDownClass()

    def setUp(self):
        CAPTURED_MESSAGES.clear()

    def test_health_check(self):
        url = f"http://127.0.0.1:{self.port}/health"
        with urllib.request.urlopen(url) as res:
            self.assertEqual(res.status, 200)
            data = json.loads(res.read().decode())
            self.assertEqual(data["status"], "healthy")
            self.assertEqual(data["service"], "mock-whatsapp")

    def test_meta_webhook_verification(self):
        url = f"http://127.0.0.1:{self.port}/webhook?hub.mode=subscribe&hub.challenge=test_chall_123&hub.verify_token=tok"
        with urllib.request.urlopen(url) as res:
            self.assertEqual(res.status, 200)
            self.assertEqual(res.read().decode(), "test_chall_123")

    def test_meta_webhook_verification_failure_on_bad_mode(self):
        url = f"http://127.0.0.1:{self.port}/webhook?hub.mode=invalid&hub.challenge=test_chall_123"
        try:
            with urllib.request.urlopen(url) as res:
                self.fail("Expected HTTP 403 on invalid mode")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 403)

    def test_meta_post_message_and_capture(self):
        url = f"http://127.0.0.1:{self.port}/v25.0/1000123456/messages"
        payload = json.dumps({"to": "+15550199", "type": "text", "text": {"body": "Test message"}}).encode()
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as res:
            self.assertEqual(res.status, 200)
            data = json.loads(res.read().decode())
            self.assertEqual(data["messaging_product"], "whatsapp")
            self.assertEqual(len(data["messages"]), 1)
            self.assertTrue(data["messages"][0]["id"].startswith("wamid."))

        # Verify message was captured in memory log
        inspect_url = f"http://127.0.0.1:{self.port}/messages"
        with urllib.request.urlopen(inspect_url) as res:
            log_data = json.loads(res.read().decode())
            self.assertEqual(log_data["count"], 1)
            self.assertEqual(log_data["messages"][0]["recipient"], "+15550199")


class SafetyGuardsTest(SimpleTestCase):
    """
    Verifies that the pre-flight sentinel safely aborts if production environment,
    production database, or live Meta WhatsApp endpoints are detected.
    """

    def test_fails_on_production_env(self):
        with mock.patch.dict("os.environ", {"DJANGO_ENV": "production"}):
            with self.assertRaises(SystemExit):
                assert_safe_test_environment()

    def test_fails_on_production_database_host(self):
        with mock.patch.dict("os.environ", {"DJANGO_ENV": "staging"}):
            with override_settings(
                DATABASES={"default": {"HOST": "prod-aurora.cluster-xyz.us-east-1.rds.amazonaws.com", "NAME": "crm_staging"}},
                WHATSAPP_API_BASE_URL="http://mock-whatsapp:8080",
                EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
            ):
                with self.assertRaises(SystemExit):
                    assert_safe_test_environment()

    def test_fails_on_live_meta_whatsapp_url(self):
        with mock.patch.dict("os.environ", {"DJANGO_ENV": "staging"}):
            with override_settings(
                DATABASES={"default": {"HOST": "db", "NAME": "crm_staging"}},
                WHATSAPP_API_BASE_URL="https://graph.facebook.com",
                EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
            ):
                with self.assertRaises(SystemExit):
                    assert_safe_test_environment()

    def test_passes_on_valid_staging_configuration(self):
        with mock.patch.dict("os.environ", {"DJANGO_ENV": "staging"}):
            with override_settings(
                DATABASES={"default": {"HOST": "db", "NAME": "crm_staging"}},
                WHATSAPP_API_BASE_URL="http://mock-whatsapp:8080",
                EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
            ):
                # Should complete without raising SystemExit
                assert_safe_test_environment()

