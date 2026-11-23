# Insurance CRM – Database Migration & Schema Evolution Plan

**Document Version:** 2.0.0 (Post-Review Hardened)  
**Status:** DRAFT – PENDING PHASE 1 APPROVAL  
**Date:** November 23, 2026  
**Target Database:** PostgreSQL 15 / 16  
**Primary Goal:** Guarantee zero data loss, eliminate full-table scans, resolve concurrency race conditions, and scale smoothly to 100,000+ tickets, 500,000+ clients, and 1,000,000+ policies.

---

## 1. Schema Analysis of Existing Models & Foreign Keys

### 1.1 `Ticket` Model (`backend/tickets/models.py:8-174`)
- **Primary Key:** `id` (`BigAutoField`, 64-bit integer - PASS).
- **Business Identifier:** `ticket_no` (`CharField(max_length=20, unique=True)`).
  - *Current Generation:* `SELECT nextval('ticket_no_seq')` executed in `save()`.
  - *Identified Flaw:* `ticket_no_seq` is not created in any existing migration (`0001` through `0018`).
- **Foreign Key Relationships & Cascade Audit:**
  - `client`: `ForeignKey(Client, on_delete=models.CASCADE, related_name="tickets")`.
    - *Hazard Assessment:* `CASCADE` deletion means deleting a `Client` permanently destroys all associated tickets, timeline notes, activities, and compliance records.
    - *Correction:* Transition to `on_delete=models.PROTECT`.
  - `policy`: `ForeignKey(Policy, on_delete=models.SET_NULL, null=True, blank=True)`.
    - *Hazard Assessment:* Safe. Deleting a policy sets `ticket.policy_id = NULL` without destroying the ticket.
  - `assigned_to`: `ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)`.
    - *Hazard Assessment:* Safe. Deleting an agent unassigns the ticket without destroying it.
- **Unindexed Query Bottlenecks:**
  - `status`, `priority`, `ticket_type`, `created_at`, `renewal_date`, `discarded_at`.

### 1.2 `Client` Model (`backend/clients/models.py:5-35`)
- **Primary Key:** `id` (`BigAutoField`).
- **Business Identifier:** `client_id` (`CharField(max_length=20, unique=True)`).
  - *Collision Risk:* `CL-{uuid.uuid4().hex[:6]}` has only 16.7M keys ($16^6$). At 500,000 records, collision probability is ~100%, causing unhandled `IntegrityError` crashes.
- **Unindexed & Non-Unique Fields:**
  - `email` (`EmailField`): Non-unique; filtered on every public form submission.
  - `phone` (`CharField(max_length=15)`): Non-unique; filtered on every incoming WhatsApp webhook.
- **Incoming Foreign Keys (Referenced by other models):**
  - Referenced by `Ticket.client` (`CASCADE` -> changing to `PROTECT`).
  - Referenced by `Policy.client` (`CASCADE` -> changing to `PROTECT`).

### 1.3 `Policy` Model (`backend/policies/models.py:5-51`)
- **Primary Key:** `id` (`BigAutoField`).
- **Business Identifier:** `policy_number` (`CharField(max_length=50, unique=True)`).
- **Foreign Key:** `client`: `ForeignKey(Client, on_delete=models.CASCADE)` -> changing to `PROTECT`.
- **Unindexed Fields:** `end_date`, `status`.

### 1.4 `Binder` Model (`backend/tickets/models.py:277-311`)
- **Foreign Key:** `binder_created_by` (`ForeignKey(User, on_delete=models.SET_NULL, null=True)`).
- **Architectural Flaw:** `quote_person` and `binder_person` are raw `CharField(max_length=150)` with hardcoded string choices (`KALPAN`, `JEEL`, etc.) instead of relational ForeignKeys to `User`. This prevents relational database authorization and forces fragile string matching.

---

## 2. Strict Non-Destructive Data Integrity Directives

Per explicit engineering review rules:
> **RULE: DO NOT automatically merge or delete duplicate customer records.**

### 2.1 Why Automated Merging is Prohibited
In an insurance brokerage:
1. Distinct policyholders may share a single household email (e.g., spouses or adult dependents).
2. Different commercial entities may share an accountant's contact phone number.
3. Automatically re-pointing foreign keys or deleting "duplicate" clients can corrupt legal contract ownership and create severe regulatory liability under privacy and insurance licensing laws.

### 2.2 Non-Destructive Duplicate Management Strategy
1. **Never delete existing duplicate records.**
2. **Phase 1 Pre-Migration Analysis:** Execute non-destructive discovery queries to report all existing email and phone duplicates.
3. **Preserve Legacy Records As-Is:** Existing duplicates will remain intact in the database with their respective tickets and policies attached.
4. **Conditional Uniqueness for Future Records:**
   - Rather than an immediate hard `UNIQUE` constraint that would fail on existing duplicate emails, we deploy a **staged uniqueness roadmap**:
   - Staged Option A: Add a boolean flag `is_legacy_duplicate = models.BooleanField(default=False)`.
   - Staged Option B: Deploy a PostgreSQL **Partial Unique Index** that applies uniqueness only to newly created/verified records:
     ```sql
     CREATE UNIQUE INDEX CONCURRENTLY uniq_client_email_active 
     ON clients_client (LOWER(TRIM(email))) 
     WHERE is_legacy_duplicate = FALSE;
     ```
   - Provide an Admin Reconciliation Dashboard allowing staff to manually review duplicate candidate pairs and safely link or disambiguate them.

---

## 3. Migration Sequence & Zero-Downtime Specifications

All index creation operations on large tables must use `CREATE INDEX CONCURRENTLY`. In Django, this requires:
1. `atomic = False` on the `Migration` class.
2. `SeparateDatabaseAndState` to decouple Django's model state tracking from PostgreSQL's non-transactional DDL execution.

```
┌────────────────────────────────────────────────────────────────────────┐
│                      MIGRATION SEQUENCE GRAPH                          │
└────────────────────────────────────────────────────────────────────────┘
 [Migration 0019_tickets_create_sequence]
      │ (Creates ticket_no_seq IF NOT EXISTS; syncs to MAX)
      ▼
 [Migration 0020_tickets_add_indexes_concurrently]
      │ (atomic = False; CREATE INDEX CONCURRENTLY on Ticket & Notification)
      ▼
 [Migration 0021_clients_and_policies_indexes_concurrently]
      │ (atomic = False; CREATE INDEX CONCURRENTLY on Client & Policy)
      ▼
 [Migration 0022_clients_expand_client_id_space]
      │ (Creates client_id_seq; new records use CL-00000001; legacy intact)
      ▼
 [Migration 0023_protect_foreign_keys]
      │ (Alters Ticket.client and Policy.client from CASCADE to PROTECT)
      ▼
 [Migration 0024_binders_relational_users]
      │ (Adds quote_user and binder_user ForeignKeys to User on Binder model)
      ▼
 [Migration 0025_notifications_denormalize_metadata]
      │ (Adds direct actor and ticket columns to eliminate N+1 queries)
      ▼
 [Migration 0026_create_document_storage_models]
        (Creates TicketAttachment and PolicyDocument tables)
```

---

## 4. Exact Migration Code Specifications

### 4.1 Migration 0019: Safe Sequence Initialization (`tickets`)
- **File:** `backend/tickets/migrations/0019_create_ticket_no_seq.py`
- **Safety Guarantee:** Safe on empty, newly provisioned, or heavily populated existing databases. Uses `IF NOT EXISTS` and calculates numerical maximum safely with regex fallback.

```python
from django.db import migrations

def create_and_sync_ticket_sequence(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return

    with schema_editor.connection.cursor() as cursor:
        # 1. Create sequence safely if it does not already exist
        cursor.execute("CREATE SEQUENCE IF NOT EXISTS ticket_no_seq START WITH 1;")

        # 2. Extract highest numerical suffix from ticket_no (e.g. 'INS-00043' -> 43)
        cursor.execute("""
            SELECT COALESCE(
                MAX(
                    NULLIF(
                        REGEXP_REPLACE(ticket_no, '^[^0-9]+', ''),
                        ''
                    )::BIGINT
                ),
                0
            ) FROM tickets_ticket;
        """)
        max_num = cursor.fetchone()[0]

        # 3. Synchronize sequence value so nextval() will not collide
        if max_num > 0:
            cursor.execute("SELECT setval('ticket_no_seq', %s, true);", [max_num])
        else:
            cursor.execute("SELECT setval('ticket_no_seq', 1, false);")

def drop_ticket_sequence(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        with schema_editor.connection.cursor() as cursor:
            cursor.execute("DROP SEQUENCE IF EXISTS ticket_no_seq;")

class Migration(migrations.Migration):
    dependencies = [
        ('tickets', '0018_alter_binder_binder_date_alter_binder_binder_person_and_more'),
    ]

    operations = [
        migrations.RunPython(create_and_sync_ticket_sequence, reverse_code=drop_ticket_sequence),
    ]
```

---

### 4.2 Migration 0020: Non-Atomic Concurrent Indexing on `Ticket` & `Notification`
- **File:** `backend/tickets/migrations/0020_add_ticket_indexes_concurrently.py`
- **Execution Mode:** `atomic = False` (Mandatory for PostgreSQL `CREATE INDEX CONCURRENTLY`).
- **Locks:** Acquires only a `SHARE UPDATE EXCLUSIVE` lock, which **does not block concurrent SELECT, INSERT, UPDATE, or DELETE operations**.

```python
from django.db import migrations

class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('tickets', '0019_create_ticket_no_seq'),
    ]

    operations = [
        # 1. Single-column indexes
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ticket_status ON tickets_ticket (status);",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_status;"
        ),
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ticket_priority ON tickets_ticket (priority);",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_priority;"
        ),
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ticket_ticket_type ON tickets_ticket (ticket_type);",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_ticket_type;"
        ),
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ticket_created_at ON tickets_ticket (created_at DESC);",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_created_at;"
        ),
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ticket_renewal_date ON tickets_ticket (renewal_date) WHERE renewal_date IS NOT NULL;",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_renewal_date;"
        ),
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ticket_discarded_at ON tickets_ticket (discarded_at) WHERE discarded_at IS NOT NULL;",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_discarded_at;"
        ),
        # 2. Composite indexes for high-frequency queries
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ticket_assigned_status_created ON tickets_ticket (assigned_to_id, status, created_at DESC);",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_assigned_status_created;"
        ),
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ticket_type_status_created ON tickets_ticket (ticket_type, status, created_at DESC);",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_type_status_created;"
        ),
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ticket_status_discarded ON tickets_ticket (status, discarded_at) WHERE status = 'DISCARDED';",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_status_discarded;"
        ),
        # 3. Notification bell unread index
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_notification_user_unread ON tickets_notification (user_id, is_read, created_at DESC);",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_notification_user_unread;"
        ),
    ]
```

---

### 4.3 Migration 0021: Non-Atomic Concurrent Indexing on `Client` & `Policy`
- **File:** `backend/clients/migrations/0003_add_client_policy_indexes.py`

```python
from django.db import migrations

class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('clients', '0002_add_occupation'),
    ]

    operations = [
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_client_email_lower ON clients_client (LOWER(TRIM(email)));",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_client_email_lower;"
        ),
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_client_phone ON clients_client (phone);",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_client_phone;"
        ),
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_policy_end_date ON policies_policy (end_date);",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_policy_end_date;"
        ),
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_policy_status ON policies_policy (status);",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS idx_policy_status;"
        ),
    ]
```

---

### 4.4 Migration 0022: Safe Client ID Sequence Expansion
- **File:** `backend/clients/migrations/0004_create_client_id_seq.py`
- **Strategy:** Retains all existing `CL-XXXXXX` IDs untouched. New records generated via sequence `CL-{nextval('client_id_seq'):08d}`.

```python
from django.db import migrations

def create_client_id_sequence(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        with schema_editor.connection.cursor() as cursor:
            cursor.execute("CREATE SEQUENCE IF NOT EXISTS client_id_seq START WITH 1;")

def drop_client_id_sequence(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        with schema_editor.connection.cursor() as cursor:
            cursor.execute("DROP SEQUENCE IF EXISTS client_id_seq;")

class Migration(migrations.Migration):
    dependencies = [
        ('clients', '0003_add_client_policy_indexes'),
    ]

    operations = [
        migrations.RunPython(create_client_id_sequence, reverse_code=drop_client_id_sequence),
    ]
```

---

### 4.5 Migration 0023: Accidental Deletion Protection (`CASCADE` -> `PROTECT`)
- **File:** `backend/tickets/migrations/0021_protect_client_fk.py`
- **Database Impact:** In PostgreSQL, Django foreign keys are backed by `REFERENCES ... ON DELETE NO ACTION`. Changing Django's `on_delete` from `models.CASCADE` to `models.PROTECT` modifies Django's Python ORM deletion rules. No heavy table lock or table rewrite occurs.

```python
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [
        ('tickets', '0020_add_ticket_indexes_concurrently'),
        ('clients', '0004_create_client_id_seq'),
    ]

    operations = [
        migrations.AlterField(
            model_name='ticket',
            name='client',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name='tickets',
                to='clients.client'
            ),
        ),
    ]
```

---

### 4.6 Migration 0024: Relational ForeignKeys on `Binder`
- **File:** `backend/tickets/migrations/0022_add_binder_user_fks.py`
- **Solution to Authorization Gap:** Replaces text-based username matching with relational foreign keys:
  - `quote_user`: `ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='quoted_binders')`
  - `binder_user`: `ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='bound_binders')`
  - Existing text fields (`quote_person`, `binder_person`) remain preserved for legacy compatibility during transition.

---

## 5. Phase 1 Approval Checklist (Mandatory Pre-Flight)

Before requesting execution approval, verify every item on this checklist:

### 1. Exact Migration Sequence
- `tickets.0019`: Safe creation and synchronization of `ticket_no_seq`.
- `tickets.0020`: Non-atomic concurrent indexing on `tickets_ticket` and `tickets_notification`.
- `clients.0003`: Non-atomic concurrent indexing on `clients_client` and `policies_policy`.
- `clients.0004`: Creation of `client_id_seq` for 8-digit client IDs.
- `tickets.0021`: Update `Ticket.client` constraint to `models.PROTECT`.
- `tickets.0022`: Add relational `quote_user` and `binder_user` FKs to `Binder`.

### 2. Database Schema Changes Summary
- **New Sequences:** `ticket_no_seq`, `client_id_seq`.
- **New Indexes:** 10 indexes on `Ticket`, 2 on `Client`, 2 on `Policy`, 1 on `Notification`.
- **Modified Constraints:** `Ticket.client` FK set to `PROTECT` (prevents cascade deletion).
- **New Columns on Binder:** `quote_user_id` (nullable FK), `binder_user_id` (nullable FK).

### 3. Pre-Migration Health Checks
Run before starting migrations:
```sql
-- 1. Check active database connections and long-running locks
SELECT pid, now() - pg_stat_activity.query_start AS duration, query, state
FROM pg_stat_activity
WHERE state != 'idle' AND (now() - pg_stat_activity.query_start) > interval '10 seconds';

-- 2. Check disk space (ensure at least 25% free disk for index builds)
SELECT pg_size_pretty(pg_database_size(current_database())) AS db_size;

-- 3. Check sequence status
SELECT sequence_name FROM information_schema.sequences WHERE sequence_name = 'ticket_no_seq';
```

### 4. Duplicate-Data Analysis (Read-Only Pre-Flight)
Run to inspect existing client duplicate volume without altering records:
```sql
-- Email duplicate candidate groups
SELECT LOWER(TRIM(email)) AS email_norm, COUNT(*) AS dup_count, ARRAY_AGG(id) AS client_ids
FROM clients_client
GROUP BY LOWER(TRIM(email))
HAVING COUNT(*) > 1;

-- Phone duplicate candidate groups
SELECT TRIM(phone) AS phone_norm, COUNT(*) AS dup_count, ARRAY_AGG(id) AS client_ids
FROM clients_client
GROUP BY TRIM(phone)
HAVING COUNT(*) > 1;
```

### 5. Index Creation Strategy
- All indexes created with `CONCURRENTLY`.
- `atomic = False` set on migration classes.
- Zero write blocking on production tickets.

### 6. Production Backup Verification
- Full snapshot executed and confirmed via `pg_dump` or AWS RDS Snapshot.
- Backup file size verified non-zero.
- Backup checksum recorded.

### 7. Rollback SQL Strategy
- Down migration SQL verified for every migration (see Section 6 below).
- Single-command rollback: `python manage.py migrate tickets 0018`.

### 8. Staging Test Procedure
- Restore full production dump into isolated staging DB.
- Run migrations: `python manage.py migrate`.
- Run post-migration sanity tests: ticket creation, client creation, listing, filtering.

### 9. Post-Migration Integrity Checks
```sql
-- 1. Verify sequence nextval operates properly
SELECT nextval('ticket_no_seq');

-- 2. Verify all new indexes are valid (not invalid/failed)
SELECT indisvalid, indexrelid::regclass 
FROM pg_index 
WHERE indisvalid = false; -- MUST RETURN 0 ROWS

-- 3. Verify foreign key protection
-- Attempting to delete a client with tickets must fail:
BEGIN;
DELETE FROM clients_client WHERE id IN (SELECT client_id FROM tickets_ticket LIMIT 1);
-- Expected result: ERROR: update or delete on table "clients_client" violates foreign key constraint
ROLLBACK;
```

### 10. Table Locking & User Impact Assessment
| Migration | Table Affected | Lock Acquired | Can Users Continue Creating/Editing? | Downtime Required? |
| :--- | :--- | :--- | :---: | :---: |
| `0019_create_ticket_no_seq` | `tickets_ticket` (reads MAX) | `AccessShareLock` | **YES** (Standard read) | **ZERO DOWNTIME** |
| `0020_add_ticket_indexes` | `tickets_ticket`, `notification`| `ShareUpdateExclusive` | **YES** (`CONCURRENTLY` allows all reads & writes) | **ZERO DOWNTIME** |
| `0021_add_client_indexes` | `clients_client`, `policy` | `ShareUpdateExclusive` | **YES** (`CONCURRENTLY` allows all reads & writes) | **ZERO DOWNTIME** |
| `0022_create_client_id_seq`| `clients_client` | None (New Sequence) | **YES** | **ZERO DOWNTIME** |
| `0023_protect_client_fk` | `tickets_ticket` | Django State / Metadata | **YES** | **ZERO DOWNTIME** |
| `0024_add_binder_user_fks` | `tickets_binder` | `AccessExclusive` (<50ms) | **YES** (Nullable column addition is instant in Postgres) | **ZERO DOWNTIME** |

---

## 6. Exact Rollback Script

If any migration step fails on staging or production:

```sql
-- ROLLBACK SCRIPT FOR PHASE 1 MIGRATIONS
DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_status;
DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_priority;
DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_ticket_type;
DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_created_at;
DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_renewal_date;
DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_discarded_at;
DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_assigned_status_created;
DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_type_status_created;
DROP INDEX CONCURRENTLY IF EXISTS idx_ticket_status_discarded;
DROP INDEX CONCURRENTLY IF EXISTS idx_notification_user_unread;
DROP INDEX CONCURRENTLY IF EXISTS idx_client_email_lower;
DROP INDEX CONCURRENTLY IF EXISTS idx_client_phone;
DROP INDEX CONCURRENTLY IF EXISTS idx_policy_end_date;
DROP INDEX CONCURRENTLY IF EXISTS idx_policy_status;

-- Sequences rollback (only if needed)
-- DROP SEQUENCE IF EXISTS ticket_no_seq;
-- DROP SEQUENCE IF EXISTS client_id_seq;
```
