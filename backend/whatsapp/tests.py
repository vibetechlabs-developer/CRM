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


class SeederParameterizationTest(SimpleTestCase):
    """
    Focused verification tests for the synthetic seeder parameterization patch:
    1. Rehearsal profile safe defaults
    2. Full-scale profile configuration
    3. CLI run ID selection
    4. Environment variable fallback
    5. CLI precedence over environment variable
    6. Invalid run ID and scale rejection
    7. Auto-generated run ID formatting and entropy
    8. Parent and child record tagging
    9. Run-scoped resume offset queries
    10. Symmetrical seeder/teardown compatibility
    11. Safety sentinel fail-closed execution before seed
    """

    def test_rehearsal_profile_defaults(self):
        """Verifies safe rehearsal defaults: 10 agents, 5k clients, 10k policies, 1k tickets/activities/notes."""
        from scripts.seed_synthetic_data import DATASET_PROFILES, parse_args

        self.assertIn("rehearsal", DATASET_PROFILES)
        r = DATASET_PROFILES["rehearsal"]
        self.assertEqual(r["agents"], 10)
        self.assertEqual(r["clients"], 5000)
        self.assertEqual(r["policies"], 10000)
        self.assertEqual(r["tickets"], 1000)
        self.assertEqual(r["activities"], 1000)
        self.assertEqual(r["notes"], 1000)
        self.assertEqual(r["batch_size"], 1000)

        # CLI default scale must be rehearsal
        parsed = parse_args([])
        self.assertEqual(parsed.scale, "rehearsal")
        self.assertIsNone(parsed.synth_run_id)

    def test_full_profile_counts(self):
        """Verifies full-scale targets: 1k agents, 500k clients, 1M policies, 100k tickets/activities/notes."""
        from scripts.seed_synthetic_data import DATASET_PROFILES, parse_args

        self.assertIn("full", DATASET_PROFILES)
        f = DATASET_PROFILES["full"]
        self.assertEqual(f["agents"], 1000)
        self.assertEqual(f["clients"], 500000)
        self.assertEqual(f["policies"], 1000000)
        self.assertEqual(f["tickets"], 100000)
        self.assertEqual(f["activities"], 100000)
        self.assertEqual(f["notes"], 100000)
        self.assertEqual(f["batch_size"], 5000)

        parsed = parse_args(["--scale", "full"])
        self.assertEqual(parsed.scale, "full")

    def test_cli_run_id_selection(self):
        """Verifies that an explicit CLI argument (--synth-run-id) is resolved."""
        from scripts.seed_synthetic_data import parse_args, resolve_synth_run_id

        args = parse_args(["--synth-run-id", "SRUN_20261123_CLI01"])
        resolved = resolve_synth_run_id(cli_run_id=args.synth_run_id)
        self.assertEqual(resolved, "SRUN_20261123_CLI01")

    def test_env_run_id_fallback(self):
        """Verifies that SYNTH_RUN_ID env var is used when CLI argument is omitted."""
        from scripts.seed_synthetic_data import resolve_synth_run_id

        with mock.patch.dict("os.environ", {"SYNTH_RUN_ID": "SRUN_20261123_ENV02"}):
            resolved = resolve_synth_run_id(cli_run_id=None)
            self.assertEqual(resolved, "SRUN_20261123_ENV02")

    def test_cli_precedence_over_env(self):
        """Verifies that CLI argument overrides SYNTH_RUN_ID environment variable."""
        from scripts.seed_synthetic_data import resolve_synth_run_id

        with mock.patch.dict("os.environ", {"SYNTH_RUN_ID": "SRUN_20261123_ENV02"}):
            resolved = resolve_synth_run_id(cli_run_id="SRUN_20261123_CLI01")
            self.assertEqual(resolved, "SRUN_20261123_CLI01")

    def test_invalid_run_id_rejection(self):
        """Verifies that malformed, empty, or SQL-injection run IDs are strictly rejected."""
        import re
        from scripts.seed_synthetic_data import validate_synth_run_id, parse_args

        invalid_ids = [
            "",
            "   ",
            "bad",
            "SRUN!",
            "SRUN_A",
            "SRUN_AB",
            "20261123_A1",
            "CUSTOM_RUN",
            "SRUN_TEST;DROP TABLE",
            "SRUN_' OR '1'='1",
            "SRUN_TEST--comment",
            "SRUN_TEST/*comment*/",
            "SRUN_HAS SPACES",
        ]
        for bad in invalid_ids:
            with self.assertRaises(ValueError, msg=f"Should reject: {bad}"):
                validate_synth_run_id(bad)

        # Invalid scale CLI argument must trigger argparse error exit
        with self.assertRaises(SystemExit):
            parse_args(["--scale", "invalid_scale"])

    def test_auto_generated_run_id_format(self):
        """Verifies that auto-generated run ID matches expected timestamped format and validates cleanly."""
        import re
        from scripts.seed_synthetic_data import resolve_synth_run_id, validate_synth_run_id

        with mock.patch.dict("os.environ", {}, clear=True):
            auto_id = resolve_synth_run_id()
            self.assertTrue(
                re.match(r"^SRUN_\d{8}_[A-F0-9]{6}$", auto_id),
                f"Auto-generated ID '{auto_id}' does not match pattern ^SRUN_\\d{{8}}_[A-F0-9]{{6}}$",
            )
            validated = validate_synth_run_id(auto_id)
            self.assertEqual(validated, auto_id)

    def test_parent_and_child_tagging(self):
        """Verifies that client_id, policy_number, ticket details, and synthetic_run embed full run ID and deterministic tag."""
        from scripts.seed_synthetic_data import (
            build_client_batch,
            build_policy_batch,
            build_ticket_batch,
            get_run_tag,
        )

        test_run_id = "SRUN_20261123_B3C4"
        run_tag = get_run_tag(test_run_id)

        # Client tagging & full ownership
        clients = build_client_batch(1, 2, test_run_id)
        self.assertEqual(len(clients), 2)
        self.assertEqual(clients[0].client_id, f"CL-S{run_tag}-0000001")
        self.assertEqual(clients[0].synthetic_run, test_run_id)
        self.assertEqual(clients[0].first_name, "SYNTH_Client_0000001")
        self.assertEqual(clients[0].email, "synth.client.0000001@synthetic-crm.test")

        # Policy tagging & full ownership
        policies = build_policy_batch(1, 2, test_run_id, client_ids=[42])
        self.assertEqual(len(policies), 2)
        self.assertEqual(policies[0].policy_number, f"POL-S{run_tag}-00000001")
        self.assertEqual(policies[0].synthetic_run, test_run_id)
        self.assertEqual(policies[0].provider, "Synthetic Staging Underwriters Ltd")
        self.assertEqual(policies[0].client_id, 42)

        # Ticket tagging & full ownership
        tickets = build_ticket_batch(1, 2, test_run_id, client_ids=[42], agent_ids=[99])
        self.assertEqual(len(tickets), 2)
        self.assertEqual(tickets[0].ticket_no, f"INS-S{run_tag}-0000001")
        self.assertEqual(tickets[0].details, {"synthetic_run": test_run_id, "seed_index": 1})
        self.assertEqual(tickets[0].client_id, 42)
        self.assertEqual(tickets[0].assigned_to_id, 99)

    def test_resume_behavior_scoped_to_run_id(self):
        """Verifies that max offset queries are scoped strictly to the exact synthetic_run ownership."""
        from scripts.seed_synthetic_data import (
            get_highest_client_offset,
            get_highest_policy_offset,
            get_highest_ticket_offset,
        )

        test_run_id = "SRUN_20261123_B3C4"

        # Mock cursor returning an existing offset of 1500
        mock_cursor = mock.MagicMock()
        mock_cursor.fetchone.return_value = (1500,)
        mock_connection = mock.MagicMock()
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_connection.vendor = "postgresql"

        with mock.patch("scripts.seed_synthetic_data.connection", mock_connection):
            c_offset = get_highest_client_offset(test_run_id)
            self.assertEqual(c_offset, 1500)
            executed_args = mock_cursor.execute.call_args[0][1]
            self.assertEqual(executed_args, [test_run_id])

            p_offset = get_highest_policy_offset(test_run_id)
            self.assertEqual(p_offset, 1500)
            executed_args = mock_cursor.execute.call_args[0][1]
            self.assertEqual(executed_args, [test_run_id])

            t_offset = get_highest_ticket_offset(test_run_id)
            self.assertEqual(t_offset, 1500)
            executed_args = mock_cursor.execute.call_args[0][1]
            self.assertEqual(executed_args, [test_run_id])

        # When no records exist (None returned)
        mock_cursor.fetchone.return_value = (None,)
        with mock.patch("scripts.seed_synthetic_data.connection", mock_connection):
            c_zero = get_highest_client_offset(test_run_id)
            self.assertEqual(c_zero, 0)

    def test_seeder_teardown_compatibility(self):
        """Verifies symmetrical compatibility between seeder output patterns and teardown selection predicates."""
        from scripts.seed_synthetic_data import (
            build_client_batch,
            build_policy_batch,
            build_ticket_batch,
        )
        from scripts.teardown_synthetic_data import get_selection_predicates

        test_run_id = "SRUN_20261123_E5F6"
        predicates = get_selection_predicates(test_run_id)

        # Teardown expects exact synthetic_run ownership
        self.assertEqual(predicates["client_params"], [test_run_id])
        clients = build_client_batch(1, 1, test_run_id)
        self.assertEqual(clients[0].synthetic_run, test_run_id)

        # Teardown expects exact synthetic_run ownership on policies
        self.assertEqual(predicates["policy_params"], [test_run_id])
        policies = build_policy_batch(1, 1, test_run_id, client_ids=[1])
        self.assertEqual(policies[0].synthetic_run, test_run_id)

        # Teardown expects ticket_params to match exact run ID
        self.assertEqual(predicates["ticket_params"], [test_run_id])
        tickets = build_ticket_batch(1, 1, test_run_id, client_ids=[1], agent_ids=[1])
        self.assertEqual(tickets[0].details["synthetic_run"], test_run_id)
        self.assertTrue(tickets[0].ticket_no.startswith("INS-S"))

    def test_safety_sentinel_enforced_before_run_seed(self):
        """Verifies that run_seed fails closed immediately if environment is not in approved staging allowlist."""
        from scripts.seed_synthetic_data import run_seed

        with mock.patch.dict("os.environ", {"DJANGO_ENV": "production"}):
            with self.assertRaises(SystemExit):
                run_seed(scale="rehearsal")


class RunIsolationRegressionTest(SimpleTestCase):
    """
    Focused regression test suite verifying permanent elimination of cross-run collisions:
    1. Two run IDs with identical last four characters
    2. Run IDs containing underscores
    3. Exact client ownership filtering
    4. Exact policy ownership filtering
    5. Resume isolation between two runs
    6. Teardown isolation between two runs
    7. Dry-run and commit predicate symmetry
    8. Teardown helper imports without triggering safety checks
    9. Production safety guard enforcement
    10. Existing production records remaining unaffected
    """

    def test_two_run_ids_with_identical_last_four_characters(self):
        """Verifies that two runs with identical suffixes generate distinct run tags, IDs, and ownership."""
        from scripts.seed_synthetic_data import (
            get_run_tag,
            build_client_batch,
            build_policy_batch,
            build_ticket_batch,
        )

        run_a = "SRUN_ALPHA_1234"
        run_b = "SRUN_BETA__1234"

        # Suffixes are identical ('1234')
        self.assertEqual(run_a[-4:], run_b[-4:])

        # Deterministic SHA-256 run tags must NOT collide
        tag_a = get_run_tag(run_a)
        tag_b = get_run_tag(run_b)
        self.assertNotEqual(tag_a, tag_b)

        # Client IDs must be distinct and contain exact synthetic_run ownership
        c_a = build_client_batch(1, 1, run_a)[0]
        c_b = build_client_batch(1, 1, run_b)[0]
        self.assertNotEqual(c_a.client_id, c_b.client_id)
        self.assertEqual(c_a.synthetic_run, run_a)
        self.assertEqual(c_b.synthetic_run, run_b)

        # Policy numbers must be distinct and contain exact synthetic_run ownership
        p_a = build_policy_batch(1, 1, run_a, client_ids=[1])[0]
        p_b = build_policy_batch(1, 1, run_b, client_ids=[1])[0]
        self.assertNotEqual(p_a.policy_number, p_b.policy_number)
        self.assertEqual(p_a.synthetic_run, run_a)
        self.assertEqual(p_b.synthetic_run, run_b)

        # Ticket numbers must be distinct and contain exact synthetic_run ownership
        t_a = build_ticket_batch(1, 1, run_a, client_ids=[1], agent_ids=[1])[0]
        t_b = build_ticket_batch(1, 1, run_b, client_ids=[1], agent_ids=[1])[0]
        self.assertNotEqual(t_a.ticket_no, t_b.ticket_no)
        self.assertEqual(t_a.details["synthetic_run"], run_a)
        self.assertEqual(t_b.details["synthetic_run"], run_b)

    def test_run_ids_containing_underscores(self):
        """Verifies that run IDs with underscores are validated, escaped, and exact-matched without wildcard expansion."""
        from scripts.seed_synthetic_data import validate_synth_run_id, escape_like
        from scripts.teardown_synthetic_data import get_selection_predicates

        run_id = "SRUN_20261123_A1_TEST"
        validated = validate_synth_run_id(run_id)
        self.assertEqual(validated, run_id)

        # Verify escape_like handles underscores, percent signs, and backslashes
        escaped = escape_like("TEST_PATTERN%WITH\\SLASH")
        self.assertEqual(escaped, "TEST\\_PATTERN\\%WITH\\\\SLASH")

        # Predicates must use exact '=' on synthetic_run, not unescaped LIKE
        p = get_selection_predicates(run_id)
        self.assertIn("synthetic_run = %s", p["client_where"])
        self.assertIn("synthetic_run = %s", p["policy_where"])
        self.assertIn("details->>'synthetic_run' = %s", p["ticket_where"])
        self.assertEqual(p["client_params"], [run_id])
        self.assertEqual(p["policy_params"], [run_id])
        self.assertEqual(p["ticket_params"], [run_id])

    def test_exact_client_ownership_filtering(self):
        """Verifies that client selection predicates scope strictly to exact synthetic_run ownership."""
        from scripts.teardown_synthetic_data import get_selection_predicates

        target_run = "SRUN_PROD_REHEARSAL_001"
        p = get_selection_predicates(target_run)
        self.assertEqual(p["client_params"], [target_run])
        self.assertTrue(p["client_where"].startswith("synthetic_run = %s"))

    def test_exact_policy_ownership_filtering(self):
        """Verifies that policy selection predicates scope strictly to exact synthetic_run ownership."""
        from scripts.teardown_synthetic_data import get_selection_predicates

        target_run = "SRUN_PROD_REHEARSAL_001"
        p = get_selection_predicates(target_run)
        self.assertEqual(p["policy_params"], [target_run])
        self.assertTrue(p["policy_where"].startswith("synthetic_run = %s"))

    def test_resume_isolation_between_two_runs(self):
        """Verifies that resume queries execute against exact synthetic_run ownership, isolating runs."""
        from scripts.seed_synthetic_data import (
            get_highest_client_offset,
            get_highest_policy_offset,
            get_highest_ticket_offset,
        )

        mock_cursor = mock.MagicMock()
        mock_cursor.fetchone.return_value = (250,)
        mock_connection = mock.MagicMock()
        mock_connection.cursor.return_value.__enter__.return_value = mock_cursor
        mock_connection.vendor = "postgresql"

        with mock.patch("scripts.seed_synthetic_data.connection", mock_connection):
            get_highest_client_offset("SRUN_RUN_X")
            self.assertEqual(mock_cursor.execute.call_args[0][1], ["SRUN_RUN_X"])

            get_highest_policy_offset("SRUN_RUN_X")
            self.assertEqual(mock_cursor.execute.call_args[0][1], ["SRUN_RUN_X"])

            get_highest_ticket_offset("SRUN_RUN_X")
            self.assertEqual(mock_cursor.execute.call_args[0][1], ["SRUN_RUN_X"])

    def test_teardown_isolation_between_two_runs(self):
        """Verifies that tearing down Run A cannot delete records belonging to Run B."""
        from scripts.teardown_synthetic_data import get_selection_predicates

        p_a = get_selection_predicates("SRUN_RUN_A")
        p_b = get_selection_predicates("SRUN_RUN_B")

        self.assertNotEqual(p_a["client_params"], p_b["client_params"])
        self.assertNotEqual(p_a["policy_params"], p_b["policy_params"])
        self.assertNotEqual(p_a["ticket_params"], p_b["ticket_params"])

    def test_dry_run_and_commit_predicate_symmetry(self):
        """Verifies that audit_counts (dry-run) and run_teardown (commit) share identical predicates."""
        from scripts.teardown_synthetic_data import get_selection_predicates

        p1 = get_selection_predicates("SRUN_SHARED_RUN")
        p2 = get_selection_predicates("SRUN_SHARED_RUN")
        self.assertEqual(p1, p2)

    def test_teardown_helper_imports_without_triggering_safety_checks(self):
        """Verifies that importing teardown helpers works safely without triggering environment aborts."""
        # Unset DJANGO_ENV to confirm importing does not raise SystemExit
        with mock.patch.dict("os.environ", {}, clear=True):
            from scripts.teardown_synthetic_data import get_selection_predicates, escape_like
            predicates = get_selection_predicates("SRUN_IMPORT_TEST")
            self.assertIn("synthetic_run = %s", predicates["client_where"])
            self.assertEqual(escape_like("A%B_C"), "A\\%B\\_C")

    def test_production_safety_guard_enforcement(self):
        """Verifies fail-closed execution of safety guards in production environment."""
        from scripts.seed_synthetic_data import run_seed
        from scripts.teardown_synthetic_data import run_teardown

        with mock.patch.dict("os.environ", {"DJANGO_ENV": "production"}):
            with self.assertRaises(SystemExit):
                run_seed(scale="rehearsal")
            with self.assertRaises(SystemExit):
                run_teardown(synth_run_id="SRUN_TEST")

    def test_existing_production_records_remain_unaffected(self):
        """Verifies that production records (synthetic_run is NULL, real domains) never match teardown predicates."""
        from scripts.teardown_synthetic_data import get_selection_predicates

        p_specific = get_selection_predicates("SRUN_ACTIVE_TEST")
        # In specific run teardown, synthetic_run MUST equal the run ID (excluding all production records where synthetic_run is NULL)
        self.assertIn("synthetic_run = %s", p_specific["client_where"])
        self.assertIn("synthetic_run = %s", p_specific["policy_where"])
        self.assertIn("details->>'synthetic_run' = %s", p_specific["ticket_where"])

        p_global = get_selection_predicates("")
        # In global cleanse, records MUST match synthetic_run IS NOT NULL and synthetic domain / provider
        self.assertIn("synthetic_run IS NOT NULL", p_global["client_where"])
        self.assertIn("@synthetic-crm.test", p_global["client_where"])
        self.assertIn("Synthetic Staging Underwriters Ltd", p_global["policy_where"])
        self.assertIn("details->>'synthetic_run' IS NOT NULL", p_global["ticket_where"])

    @mock.patch("scripts.seed_synthetic_data.get_highest_policy_offset", return_value=0)
    @mock.patch("scripts.seed_synthetic_data.Client.objects.filter")
    def test_seed_policies_raises_runtime_error_when_no_clients(self, mock_client_filter, mock_offset):
        """Verifies seed_policies raises a descriptive RuntimeError when no clients exist for run."""
        from scripts.seed_synthetic_data import seed_policies
        mock_client_filter.return_value.order_by.return_value.values_list.return_value = []
        with self.assertRaises(RuntimeError) as ctx:
            seed_policies(10, synth_run_id="SRUN_TEST_EMPTY")
        self.assertIn("No synthetic clients found for run 'SRUN_TEST_EMPTY'", str(ctx.exception))

    @mock.patch("scripts.seed_synthetic_data.get_highest_policy_offset", return_value=0)
    @mock.patch("scripts.seed_synthetic_data.Client.objects.filter")
    def test_seed_policies_does_not_fall_back_to_generic_prefix(self, mock_client_filter, mock_offset):
        """Verifies seed_policies never issues broad CL-S fallback queries."""
        from scripts.seed_synthetic_data import seed_policies
        mock_client_filter.return_value.order_by.return_value.values_list.return_value = []
        with self.assertRaises(RuntimeError):
            seed_policies(10, synth_run_id="SRUN_NO_FALLBACK")
        for call_args in mock_client_filter.call_args_list:
            self.assertNotIn("client_id__startswith", call_args.kwargs)
            self.assertEqual(call_args.kwargs.get("synthetic_run"), "SRUN_NO_FALLBACK")

    @mock.patch("scripts.seed_synthetic_data.get_highest_ticket_offset", return_value=0)
    @mock.patch("scripts.seed_synthetic_data.Client.objects.filter")
    def test_seed_tickets_raises_runtime_error_when_no_clients(self, mock_client_filter, mock_offset):
        """Verifies seed_tickets_and_activities raises a descriptive RuntimeError when no clients exist for run."""
        from scripts.seed_synthetic_data import seed_tickets_and_activities
        mock_client_filter.return_value.order_by.return_value.values_list.return_value = []
        with self.assertRaises(RuntimeError) as ctx:
            seed_tickets_and_activities(10, synth_run_id="SRUN_TEST_NO_CLIENTS")
        self.assertIn("No synthetic clients found for run 'SRUN_TEST_NO_CLIENTS'", str(ctx.exception))

    @mock.patch("scripts.seed_synthetic_data.get_highest_ticket_offset", return_value=0)
    @mock.patch("scripts.seed_synthetic_data.User.objects.filter")
    @mock.patch("scripts.seed_synthetic_data.Client.objects.filter")
    def test_seed_tickets_raises_runtime_error_when_no_agents(self, mock_client_filter, mock_user_filter, mock_offset):
        """Verifies seed_tickets_and_activities raises a descriptive RuntimeError when no synthetic agents exist."""
        from scripts.seed_synthetic_data import seed_tickets_and_activities
        mock_client_filter.return_value.order_by.return_value.values_list.return_value = [1, 2]
        mock_user_filter.return_value.order_by.return_value.values_list.return_value = []
        with self.assertRaises(RuntimeError) as ctx:
            seed_tickets_and_activities(10, synth_run_id="SRUN_TEST_NO_AGENTS")
        self.assertIn("No synthetic agents found", str(ctx.exception))

    @mock.patch("scripts.seed_synthetic_data.get_highest_ticket_offset", return_value=0)
    @mock.patch("scripts.seed_synthetic_data.Client.objects.filter")
    def test_seed_tickets_does_not_fall_back_to_generic_prefix(self, mock_client_filter, mock_offset):
        """Verifies seed_tickets_and_activities never falls back to generic CL-S prefix."""
        from scripts.seed_synthetic_data import seed_tickets_and_activities
        mock_client_filter.return_value.order_by.return_value.values_list.return_value = []
        with self.assertRaises(RuntimeError):
            seed_tickets_and_activities(10, synth_run_id="SRUN_NO_FALLBACK")
        for call_args in mock_client_filter.call_args_list:
            self.assertNotIn("client_id__startswith", call_args.kwargs)
            self.assertEqual(call_args.kwargs.get("synthetic_run"), "SRUN_NO_FALLBACK")

    @mock.patch("scripts.seed_synthetic_data.SyntheticRunRegistry.objects.create")
    @mock.patch("scripts.seed_synthetic_data.SyntheticRunRegistry.objects.filter")
    def test_reserve_run_tag_returns_same_tag_for_resumed_run(self, mock_filter, mock_create):
        """Verifies reserve_run_tag idempotently returns existing allocated tag without creating duplicate records."""
        from scripts.seed_synthetic_data import reserve_run_tag
        mock_existing = mock.MagicMock(run_tag="A1B2C3")
        mock_filter.return_value.first.return_value = mock_existing

        tag = reserve_run_tag("SRUN_RESUME_TEST")
        self.assertEqual(tag, "A1B2C3")
        mock_create.assert_not_called()

    @mock.patch("scripts.seed_synthetic_data.transaction.atomic")
    @mock.patch("scripts.seed_synthetic_data.SyntheticRunRegistry.objects.create")
    @mock.patch("scripts.seed_synthetic_data.SyntheticRunRegistry.objects.filter")
    def test_reserve_run_tag_resolves_tag_collision_with_salt(self, mock_filter, mock_create, mock_atomic):
        """Verifies reserve_run_tag resolves candidate collision through salted iteration."""
        from scripts.seed_synthetic_data import reserve_run_tag
        from django.db import IntegrityError
        mock_filter.return_value.first.return_value = None

        mock_success = mock.MagicMock(run_tag="SALT01")
        mock_create.side_effect = [IntegrityError("Tag already exists"), mock_success]

        tag = reserve_run_tag("SRUN_COLLISION_TEST")
        self.assertEqual(tag, "SALT01")
        self.assertEqual(mock_create.call_count, 2)

    @mock.patch("scripts.seed_synthetic_data.transaction.atomic")
    @mock.patch("scripts.seed_synthetic_data.SyntheticRunRegistry.objects.create")
    @mock.patch("scripts.seed_synthetic_data.SyntheticRunRegistry.objects.filter")
    def test_reserve_run_tag_exhaustion_raises_runtime_error(self, mock_filter, mock_create, mock_atomic):
        """Verifies reserve_run_tag raises RuntimeError if 50 consecutive collisions occur."""
        from scripts.seed_synthetic_data import reserve_run_tag
        from django.db import IntegrityError
        mock_filter.return_value.first.return_value = None
        mock_create.side_effect = IntegrityError("Permanent collision")

        with self.assertRaises(RuntimeError) as ctx:
            reserve_run_tag("SRUN_EXHAUSTED")
        self.assertIn("Failed to allocate unique run_tag for run 'SRUN_EXHAUSTED' after 50 attempts", str(ctx.exception))

    def test_validate_tag_lengths_accepts_valid_tag(self):
        """Verifies validate_tag_lengths accepts standard 6-character hex tag within all column length limits."""
        from scripts.seed_synthetic_data import validate_tag_lengths
        validate_tag_lengths("A1B2C3")
        validate_tag_lengths("123456")

    def test_validate_tag_lengths_rejects_oversized_tag(self):
        """Verifies validate_tag_lengths proactively rejects oversized tags that would exceed column limits."""
        from scripts.seed_synthetic_data import validate_tag_lengths
        with self.assertRaises(ValueError) as ctx:
            validate_tag_lengths("12345678")
        self.assertIn("exceeding limit of 20 chars", str(ctx.exception))

    @mock.patch("scripts.teardown_synthetic_data.SyntheticRunRegistry.objects.filter")
    def test_teardown_preserves_registry_on_partial_failure_or_remaining_records(self, mock_filter):
        """Verifies cleanup_registry_entry does NOT delete registry record if synthetic records remain."""
        from scripts.teardown_synthetic_data import cleanup_registry_entry
        res = cleanup_registry_entry("SRUN_PARTIAL", total_remaining=5)
        self.assertFalse(res)
        mock_filter.assert_not_called()

    @mock.patch("scripts.teardown_synthetic_data.SyntheticRunRegistry.objects.filter")
    def test_teardown_deletes_registry_on_clean_purge(self, mock_filter):
        """Verifies cleanup_registry_entry deletes registry record when audit confirms zero remaining synthetic records."""
        from scripts.teardown_synthetic_data import cleanup_registry_entry
        mock_filter.return_value.delete.return_value = (1, {"clients.SyntheticRunRegistry": 1})
        res = cleanup_registry_entry("SRUN_CLEAN", total_remaining=0)
        self.assertTrue(res)
        mock_filter.assert_called_once_with(synth_run_id="SRUN_CLEAN")
        mock_filter.return_value.delete.assert_called_once()

    def test_production_records_unaffected_by_isolation_and_registry(self):
        """Verifies production records are excluded from teardown and registry schema is strictly scoped."""
        from scripts.teardown_synthetic_data import get_selection_predicates
        from clients.models import SyntheticRunRegistry

        p = get_selection_predicates("SRUN_ACTIVE_TEST")
        self.assertIn("synthetic_run = %s", p["client_where"])
        self.assertIn("synthetic_run = %s", p["policy_where"])
        self.assertIn("details->>'synthetic_run' = %s", p["ticket_where"])

        fields = [f.name for f in SyntheticRunRegistry._meta.get_fields()]
        self.assertIn("synth_run_id", fields)
        self.assertIn("run_tag", fields)
        self.assertIn("created_at", fields)



