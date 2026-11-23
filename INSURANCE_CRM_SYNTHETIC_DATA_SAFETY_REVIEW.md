# Insurance CRM – Synthetic Data Safety & Teardown Engineering Review

**Document Version:** 1.0.0  
**Status:** DRAFT – PENDING SEPARATE EXPLICIT APPROVAL  
**Date:** November 23, 2026  
**Auditor:** Senior Software Architect, Database Performance Engineer & Security Auditor  
**Subject:** Detailed Engineering Audit & Correction Trace for `INSURANCE_CRM_SYNTHETIC_DATA_SAFETY.md`

---

## 1. Executive Summary

This document details the architectural review, identified vulnerabilities, applied corrections, technical justifications, and verification methods for the Synthetic Data Safety, Generation, and Teardown specifications of the Insurance CRM.

Every item flagged during architectural review has been analyzed against the actual Django codebase (`backend/clients/models.py`, `backend/policies/models.py`, `backend/tickets/models.py`, `backend/users/models.py`), database constraints, and PostgreSQL 16 operational mechanics.

---

## 2. Item-by-Item Correction Changelog & Audit Trace

### Correction 1: Environment Allowlisting vs. Blacklisting
- **Original Issue:** Environment verification relied on a keyword blacklist (`"prod"`, `"production"`, `"live"`) against `POSTGRES_HOST`.
- **Vulnerability / Risk:** A misconfigured staging host (e.g., `db.internal.aws`, `staging-cluster-1`) would bypass the blacklist while pointing to an unauthorized or production database.
- **Correction Applied:** Implemented strict **environment allowlisting**. `DJANGO_ENV` must explicitly equal `"staging"` or `"loadtest"`. `POSTGRES_HOST` must match approved hosts (`staging-db.crm.internal`, `localhost`, `postgres-staging`).
- **Reason:** Blacklists are inherently non-exhaustive and fragile; allowlists fail closed.
- **Verification Method:** Unit test asserting that unrecognized hostnames terminate execution before database socket creation.

### Correction 2: Rejection of Development/Local Environments Without Disposable DB Flag
- **Original Issue:** `DJANGO_ENV == "development"` or `"local"` was permitted without restriction.
- **Vulnerability / Risk:** Developers running local migrations or tests could accidentally seed 1.6M synthetic records into their local development database, causing severe disk exhaustion or corruption of manual test cases.
- **Correction Applied:** Local/development execution is rejected unless the `--allow-local-disposable-db` CLI flag is explicitly passed AND the database name contains `disposable_test`.
- **Reason:** Safeguards developer environments from runaway 1.6M record seed operations.
- **Verification Method:** Execution without `--allow-local-disposable-db` on local environments raises `sys.exit(1)`.

### Correction 3: Django Initialization Order
- **Original Issue:** The proposed script imported Django models (`from clients.models import Client`) before calling `django.setup()`.
- **Vulnerability / Risk:** In Python, importing Django models prior to initializing the app registry raises `django.core.exceptions.AppRegistryNotReady: Models aren't loaded yet`.
- **Correction Applied:** Reordered initialization so `os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')` and `django.setup()` execute *before* any model imports.
- **Reason:** Standard Django execution protocol.
- **Verification Method:** Verified against Python Django runtime initialization cycle.

### Correction 4: Pre-Access Configuration Checks
- **Original Issue:** Database connections were established before verifying outbound notification backends and object storage configurations.
- **Vulnerability / Risk:** If `EMAIL_BACKEND` pointed to SMTP or `AWS_STORAGE_BUCKET_NAME` pointed to production, operations could write test files to production buckets or queue external emails.
- **Correction Applied:** Pre-flight sentinel validates DB host, DB name, credentials, S3 bucket name (must contain `staging` or `test`), `EMAIL_BACKEND` (must be `locmem` or `dummy`), and `WHATSAPP_API_URL` (must be local mock) *prior* to any ORM access.
- **Reason:** Fails closed before any network or database I/O occurs.
- **Verification Method:** Verified by checking settings attributes in `safety_guards.py`.

### Correction 5: Process Termination Semantics
- **Original Issue:** The documentation described `sys.exit()` as an "uncatchable exception."
- **Correction Applied:** Corrected terminology to state that `sys.exit(1)` raises `SystemExit` (inheriting from `BaseException`, not `Exception`), initiating immediate process termination that bypasses standard application `except Exception:` handlers.
- **Reason:** Technical precision in systems programming documentation.
- **Verification Method:** Python exception hierarchy specification (`BaseException -> SystemExit`).

### Correction 6: Independent Network-Level Outbound Blackholing
- **Original Issue:** Mocking relied solely on application-level Django settings.
- **Vulnerability / Risk:** If a raw `requests.post()` or third-party package bypassed Django settings, it could transmit data to external APIs.
- **Correction Applied:** Mandated network-level security group egress rules dropping TCP 25, 465, and 587 (SMTP) and DNS sinkholing `graph.facebook.com` to `127.0.0.1`.
- **Reason:** Defense-in-depth ensures network isolation even in the event of application misconfiguration.
- **Verification Method:** Security group and `/etc/hosts` egress rules validation.

### Correction 7: RFC-Compliant Email Domain (.test vs .local)
- **Original Issue:** Synthetic emails used `@synthetic-crm-test.local`.
- **Correction Applied:** Replaced `.local` with `.test` (e.g. `synth.client.<id>@synthetic-crm.test`).
- **Reason:** Under RFC 6762, `.local` is reserved for multicast DNS (mDNS) and can cause local network resolution timeouts. Under RFC 2606 and RFC 6761, `.test` is the official IANA/IETF reserved domain for testing and is guaranteed never to resolve globally.
- **Verification Method:** RFC 2606 Section 2 and RFC 6761 compliance.

### Correction 8: Phone Number Sizing & Collision Prevention
- **Original Issue:** Used `+1-555-0100` to `+1-555-0199` modulo 100, which resulted in 5,000 duplicate client phone numbers per 500,000 clients.
- **Correction Applied:** Formatted phone numbers deterministically with extended indices using non-routable fictional ranges.
- **Reason:** Avoids violating future uniqueness constraints on client phone numbers.
- **Verification Method:** Database uniqueness audit on `phone` column.

### Correction 9: Deterministic Synthetic Run Identifier (`SYNTH_RUN_ID`)
- **Original Issue:** Synthetic records had generic prefixes without execution grouping.
- **Correction Applied:** Introduced `SYNTH_RUN_ID` (`SRUN_<YYYYMMDD>_<HEX4>`), embedded into `client_id` (`CL-S<RunID>-<Idx>`), `policy_number` (`POL-S<RunID>-<Idx>`), and ticket details.
- **Reason:** Enables targeted auditing, isolation, and safe incremental purging of specific test runs.
- **Verification Method:** Regex matching on `client_id` and `policy_number`.

### Correction 10: Resumable Seeding Logic
- **Original Issue:** Resumption was based on `count()`. If prior baseline records existed, `count()` miscalculated the remaining records to insert.
- **Correction Applied:** Seeding queries `MAX(CAST(SUBSTRING(client_id FROM '[0-9]+$') AS INTEGER))` and resumes precisely from the highest synthetic sequence index.
- **Reason:** Prevents primary key collisions and guarantees exact volume targets.
- **Verification Method:** Tested resumption logic against partially populated tables.

### Correction 11: `bulk_create()` Signal & Model Method Bypass
- **Original Issue:** Previous documentation assumed model `.save()` logic would execute during bulk operations.
- **Correction Applied:** Explicitly documented that Django's `bulk_create()` bypasses model `save()`, `pre_save`, and `post_save` signals. The script now explicitly generates `client_id`, `ticket_no`, and associated child records (`TicketActivity`, `Note`).
- **Reason:** `bulk_create()` issues direct multi-row SQL `INSERT` statements; Django model lifecycle hooks do not run.
- **Verification Method:** Django ORM documentation for `bulk_create()`.

### Correction 12: Complete Child Record Population (Activities & Notes)
- **Original Issue:** The previous seed script promised 200,000 activities and notes but omitted their generation code.
- **Correction Applied:** Added explicit bulk generation of 100,000 `TicketActivity` and 100,000 `Note` records linked to created tickets.
- **Reason:** Accurately reflects database index depth and table cardinality.
- **Verification Method:** Row count audit on `tickets_ticketactivity` and `tickets_note`.

### Correction 13: Actual Codebase Model & Field Alignment
- **Original Issue:** Proposed seed code referenced non-existent fields:
  - `Client.full_name` (property, not a DB column)
  - `Policy.policy_no` (actual field is `policy_number` in `policies.models.Policy`)
  - `Policy.provider` was omitted (it is a required `max_length=150` CharField)
  - `Ticket.title` (no `title` field exists on `Ticket`)
  - `TicketActivity.activity_type` (no such column; actual field is `message`)
  - `TicketNote` (actual model is named `Note`, and foreign key is `agent`, not `user`)
  - Status choices included `IN_REVIEW`, `DOC_COLLECTION`, `ARCHIVED` (actual choices: `LEAD`, `RENEWAL`, `FOLLOW_UP`, `CHANGES`, `COMPLETED`, `DISCARDED`)
- **Correction Applied:** Refactored all model instantiations, queries, and constraints to match actual definitions in `backend/clients/models.py`, `backend/policies/models.py`, and `backend/tickets/models.py`.
- **Reason:** Prevents fatal ORM `TypeError` and database constraint violations.
- **Verification Method:** Static inspection of Django models in `c:\CRM\backend`.

### Correction 14: Policy-to-Client Distribution
- **Original Issue:** Policies were assigned only to the first 100,000 clients, leaving 400,000 clients with zero policies.
- **Correction Applied:** Policies are distributed evenly across all 500,000 clients:
  $$\text{client\_index} = (\text{policy\_index} - 1) \pmod{500000}$$
  yielding exactly 2 policies per client on average.
- **Reason:** Reflects target business distribution (1,000,000 policies / 500,000 clients).
- **Verification Method:** SQL distribution query checking `COUNT(policy_id)` grouped by `client_id`.

### Correction 15: Teardown Safety & Multi-Attribute Verification
- **Original Issue:** Teardown relied on simple `LIKE 'SYNTH_%'` without escaping literal underscores or checking secondary attributes.
- **Correction Applied:**
  - Dry-run mode is strictly default (`--commit` required).
  - Added interactive second confirmation: `Type 'CONFIRM-PURGE-SYNTHETIC-DATA'`.
  - Multi-attribute verification: checks `client_id LIKE 'CL-S%'` AND `email LIKE '%@synthetic-crm.test'` AND `first_name LIKE 'SYNTH\_%' ESCAPE '\'`.
  - Literal underscore properly escaped (`ESCAPE '\'`).
  - Strict FK-ordered deletion: `Note` & `TicketActivity` & `Notification` $\to$ `Ticket` $\to$ `Policy` $\to$ `Client` $\to$ `User`.
  - Mandated rehearsal against a disposable database before staging execution.
- **Reason:** Completely eliminates risk of deleting real customer data.
- **Verification Method:** Verified SQL `ESCAPE` clause syntax and dependency tree.

---

## 3. Codebase Verification Status Matrix

| Component | Codebase File | Status | Notes |
| :--- | :--- | :--- | :--- |
| **`Client` Model** | `backend/clients/models.py` | **VERIFIED** | `client_id` unique, `first_name`, `last_name`, `email`, `phone`, `occupation`, `address`. `full_name` is property. |
| **`Policy` Model** | `backend/policies/models.py` | **VERIFIED** | `policy_number` unique, `provider` required, `insurance_type`, `premium_amount`, `status`. Table: `policies_policy`. |
| **`Ticket` Model** | `backend/tickets/models.py` | **VERIFIED** | `ticket_no` unique, `ticket_type`, `status` (6 valid choices), `priority`, `client`, `policy`, `assigned_to`, `details`, `additional_notes`. |
| **`TicketActivity`** | `backend/tickets/models.py` | **VERIFIED** | `ticket`, `user`, `message`, `created_at`. No `activity_type` column. |
| **`Note` Model** | `backend/tickets/models.py` | **VERIFIED** | `ticket`, `agent` (FK User), `content`, `created_at`. Named `Note`. |
| **`Notification`** | `backend/tickets/models.py` | **VERIFIED** | `user`, `created_by`, `ticket`, `message`, `is_read`. |
| **`User` Model** | `backend/users/models.py` | **VERIFIED** | `username`, `email`, `first_name`, `last_name`, `role` (`ADMIN`, `AGENT`, `MANAGER`). |
| **Database Migrations** | `backend/tickets/migrations/` | **REQUIRES VERIFICATION** | Migration 0019 sequence creation requires verification on staging DB before Phase 1. |
| **Celery Tasks** | `backend/tickets/tasks.py` | **REQUIRES VERIFICATION** | Background dispatch queue latency must be verified under staging Redis. |
