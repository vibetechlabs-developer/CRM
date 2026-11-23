# Insurance CRM – Disaster Recovery, Backup & Data Safety Plan

**Document Version:** 1.0.0  
**Status:** DRAFT – PENDING APPROVAL  
**Document Version:** 2.0.0 (Post-Review Hardened)  
**Status:** DRAFT – PENDING PHASE 1 APPROVAL  
**Date:** November 23, 2026  
**Service Level Objectives (SLOs):**
- **Recovery Point Objective (RPO):** < 5 Minutes (Maximum potential data loss window)
- **Recovery Time Objective (RTO):** < 60 Minutes (Maximum time to restore full service)
- **Data Durability:** 99.999999999% (11 9s via Amazon S3 / Cloudflare R2)

---

## 1. Data Loss Risk Assessment & Root Causes
## 1. Threat Modeling & Data Loss Prevention

| Risk Factor | Affected Model / Component | Current State | Failure Impact |
| Risk Scenario | Cause | Impact | Mitigation Strategy |
| :--- | :--- | :--- | :--- |
| **Accidental Client Cascade** | `Ticket.client` (`backend/tickets/models.py:57`) | `on_delete=models.CASCADE` | Deleting a client accidentally wipes all ticket history, notes, and activity logs. |
| **No WAL Archiving** | PostgreSQL Server | Standalone local DB | If storage corrupts, all data since the last manual dump is permanently lost. |
| **No Automated Testing** | Backup Procedures | Status: **UNVERIFIED** | Backups that have never been restored cannot be trusted in a crisis. |
| **Unencrypted Backups** | Backup Files | None | Leaked database dumps expose sensitive customer insurance details. |
| **Attachment Loss** | Future Documents | No storage architecture | Loss of pink slips, driver's licenses, and policy binder PDFs. |
| **Accidental Cascade Deletion** | Operator deletes a client record | Destroys all associated tickets, notes, and activity | Foreign Key changed from `CASCADE` to `PROTECT` |
| **Application Compromise** | Web server compromised via remote exploit | Attacker attempts to wipe database backups | **IAM Privilege Separation:** App role is DENIED `s3:DeleteObject` |
| **Ransomware / Host Wiping** | Malicious attack against database host | Production storage encrypted or destroyed | **S3 Object Lock (Compliance Mode):** Immutable backups |
| **Hardware Crash / Bad Deployment**| Unrecoverable database host failure | Complete downtime | Continuous WAL streaming for Point-In-Time Recovery (PITR) |
| **Unverified Backups** | Silent corruption of backup files | Restore fails during actual emergency | Automated weekly restore rehearsal into ephemeral staging DB |

---

## 2. Automated PostgreSQL Backup Architecture
## 2. Immutable Backup Architecture & IAM Privilege Separation

```
[PostgreSQL Primary Database]
[PostgreSQL Primary Production DB]
         │
         ├─ Continuous WAL Streaming (Every 60s / 16MB segment)
         ├─ Continuous WAL Streaming (Every 60s / 16MB)
         │       │
         │       ▼ (Encrypted TLS 1.3)
         │  [S3 Bucket: /wal-archive/] (Versioned, Encrypted AES-256)
         │  [S3: s3://insurance-crm-backups/wal-archive/]
         │
         └─ Nightly Full Physical Backup (pgBackRest @ 02:00 AM UTC)
         └─ Nightly Physical Snapshot (pgBackRest @ 02:00 UTC)
                 │
                 ▼
            [S3 Bucket: /base-backups/] (Lifecycle: 30 Days Retention)
            [S3: s3://insurance-crm-backups/base-snapshots/]
                 │
                 ├─ S3 Object Lock (Compliance Mode - 30 Days Immutability)
                 ├─ Server-Side Encryption (AWS KMS CMK)
                 └─ IAM Policy: STRICT DENY on s3:DeleteObject for Application Role
```

### 2.1 Backup Tiers & Schedule
1. **Continuous WAL Archiving (Write-Ahead Logging):**
   - Every transaction log is archived immediately upon commit or segment closure.
   - Enables **Point-In-Time Recovery (PITR)** to any arbitrary second within the retention window.
   - Guarantees $RPO < 5\text{ minutes}$.
2. **Daily Physical Full Backup:**
   - Executed daily at 02:00 AM UTC using `pgBackRest` or AWS RDS Automated Snapshots.
   - Non-blocking (runs without exclusive table locks).
3. **Weekly Logical Dump (Logical Safety Net):**
   - Executed Sunday at 03:00 AM UTC via `pg_dump -Fc` (custom format with compression).
   - Serves as cross-version portable backup.
### 2.1 IAM Role Privilege Separation (Immutable Backups)
To guarantee backups **cannot be deleted by ordinary application users or a compromised application server**:
1. The EC2/ECS IAM role assumed by the application server has permissions strictly limited to:
   - `s3:PutObject` (to write backup files and WAL segments)
   - `s3:GetObject` (to read during verified restore commands)
   - `s3:ListBucket`
2. **Explicit Deny Policy:**
   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Sid": "DenyBackupDeletionToAppRole",
         "Effect": "Deny",
         "Principal": "*",
         "Action": [
           "s3:DeleteObject",
           "s3:DeleteObjectVersion",
           "s3:DeleteBucket",
           "s3:PutLifecycleConfiguration"
         ],
         "Resource": [
           "arn:aws:s3:::insurance-crm-backups-secure",
           "arn:aws:s3:::insurance-crm-backups-secure/*"
         ]
       }
     ]
   }
   ```
3. **S3 Object Lock in Compliance Mode:**
   - Even the AWS account root user cannot bypass or shorten the retention lock until the 30-day retention period has passed.

### 2.2 Backup Encryption & Retention Lifecycle
- **Encryption:** All backup files encrypted in transit (TLS) and at rest using AWS KMS (Key Management Service) or AES-256 server-side encryption.
- **Retention Schedule:**
  - WAL Logs: Retained for **7 days**.
  - Daily Physical Backups: Retained for **30 days**.
  - Monthly Logical Backups: Retained for **12 months** (compliance / audit archive).
  - Lifecycle Rules: S3 Transition to Glacier Flexible Retrieval after 90 days for cost optimization.

---

## 3. Accidental Deletion Protection & Soft Deletion
## 3. Automated Backup Scheduling & WAL Archiving

### 3.1 Eliminating Dangerous `CASCADE` Foreign Keys
In `backend/tickets/models.py`:
```python
# BEFORE (Hazardous):
client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="tickets")

# AFTER (Safe):
client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="tickets")
### 3.1 Continuous WAL Archiving (RPO < 5 Minutes)
In `postgresql.conf`:
```ini
wal_level = replica
archive_mode = on
archive_command = 'pgbackrest --stanza=crm_prod archive-push %p'
archive_timeout = 300  # Forces a WAL switch every 5 minutes if traffic is quiet
```
- **Business Safeguard:** If an operator attempts to delete a customer via Django Admin or API, PostgreSQL raises `ProtectedError: Cannot delete some instances of model 'Client' because they are referenced through a protected foreign key: 'Ticket.client'`.

### 3.2 Soft-Deletion Architecture for Tickets & Policies
To support regulatory compliance while allowing users to "delete" records:
1. Implement `is_deleted = models.BooleanField(default=False, db_index=True)` and `deleted_at = models.DateTimeField(null=True, blank=True)`.
2. Override `delete()`: instead of issuing SQL `DELETE`, set `is_deleted = True` and timestamp `deleted_at`.
3. Filter `is_deleted=False` by default via a custom Django manager: `objects = ActiveRecordManager()`.
### 3.2 Backup Tiers
1. **Continuous WAL Archiving:**
   - Retained for **14 days**.
   - Enables restoring to any exact second (Point-In-Time Recovery).
2. **Daily Physical Full Backup:**
   - Executed daily at **02:00 AM UTC** using `pgBackRest`.
   - Compression: `zst` (Zstandard for fast, high-compression snapshots).
3. **Weekly Logical Archive:**
   - Executed Sunday at **03:00 AM UTC** via `pg_dump -Fc`.
   - Stored in a separate Glacier deep archive for 7-year regulatory compliance.

---

## 4. Document & Attachment Disaster Recovery
## 4. Automated Weekly Staging Restore Rehearsal

### S3 / Cloudflare R2 Storage Hardening
1. **S3 Object Versioning:** Enabled. Overwritten or deleted documents can be restored instantly from previous versions.
2. **S3 Object Lock (WORM - Write Once, Read Many):** Configured in Compliance mode for official signed policy binders (retention: 7 years per insurance regulatory mandates).
3. **Cross-Region Replication (CRR):** S3 bucket in primary region (e.g., `us-east-1`) continuously replicates all document attachments to secondary region (e.g., `us-west-2`).
A backup that has never been restored is an untested assumption. An automated weekly verification script runs in an isolated sandbox to test restoration.

---

## 5. Automated Restore Rehearsal & Verification Script

Backups must be proven restorable. An automated weekly cron job will restore the latest backup into an ephemeral staging database and run validation queries.

### Automated Verification Script (`scripts/verify_backup_restore.sh`)
### Rehearsal Verification Script (`scripts/automated_restore_verification.sh`)
```bash
#!/usr/bin/env bash
set -eo pipefail

STAGING_DB_NAME="crm_restore_test_$(date +%Y%m%d_%H%M%S)"
LATEST_BACKUP_S3="s3://insurance-crm-backups-secure/daily/latest.dump"
LOCAL_TMP="/tmp/restore_test.dump"
STAGING_DB="restore_verify_$(date +%Y%m%d_%H%M%S)"
TARGET_BACKUP_S3="s3://insurance-crm-backups-secure/daily/latest.dump"
TMP_DUMP="/tmp/restore_verify.dump"

echo "[1/5] Downloading latest backup from S3..."
aws s3 cp "${LATEST_BACKUP_S3}" "${LOCAL_TMP}"
echo "[1/5] Pulling latest backup from encrypted S3..."
aws s3 cp "${TARGET_BACKUP_S3}" "${TMP_DUMP}"

echo "[2/5] Creating ephemeral PostgreSQL database: ${STAGING_DB_NAME}..."
psql -h localhost -U crm_user -d postgres -c "CREATE DATABASE ${STAGING_DB_NAME};"
echo "[2/5] Creating isolated ephemeral database..."
psql -h localhost -U crm_user -d postgres -c "CREATE DATABASE ${STAGING_DB};"

echo "[3/5] Restoring database from dump..."
pg_restore -h localhost -U crm_user -d "${STAGING_DB_NAME}" --no-owner --clean "${LOCAL_TMP}"
echo "[3/5] Restoring database into isolated sandbox..."
pg_restore -h localhost -U crm_user -d "${STAGING_DB}" --no-owner --clean "${TMP_DUMP}"

echo "[4/5] Executing automated integrity assertions..."
psql -h localhost -U crm_user -d "${STAGING_DB_NAME}" << 'EOF'
echo "[4/5] Running automated integrity checks..."
psql -h localhost -U crm_user -d "${STAGING_DB}" << 'EOF'
DO $$
DECLARE
  ticket_count BIGINT;
  client_count BIGINT;
  policy_count BIGINT;
  t_count BIGINT;
  c_count BIGINT;
  p_count BIGINT;
BEGIN
  SELECT count(*) INTO ticket_count FROM tickets_ticket;
  SELECT count(*) INTO client_count FROM clients_client;
  SELECT count(*) INTO policy_count FROM policies_policy;
  SELECT count(*) INTO t_count FROM tickets_ticket;
  SELECT count(*) INTO c_count FROM clients_client;
  SELECT count(*) INTO p_count FROM policies_policy;

  IF ticket_count = 0 THEN
    RAISE EXCEPTION 'Integrity Check Failed: tickets_ticket has 0 records!';
  IF t_count = 0 THEN
    RAISE EXCEPTION 'Verification Failed: tickets_ticket has 0 rows!';
  END IF;

  IF client_count = 0 THEN
    RAISE EXCEPTION 'Integrity Check Failed: clients_client has 0 records!';
  IF c_count = 0 THEN
    RAISE EXCEPTION 'Verification Failed: clients_client has 0 rows!';
  END IF;

  RAISE NOTICE 'SUCCESS: Verified % tickets, % clients, % policies restored.', 
    ticket_count, client_count, policy_count;
  RAISE NOTICE 'INTEGRITY VERIFIED: % tickets, % clients, % policies.', t_count, c_count, p_count;
END $$;
EOF

echo "[5/5] Dropping ephemeral test database and cleaning temp files..."
psql -h localhost -U crm_user -d postgres -c "DROP DATABASE ${STAGING_DB_NAME};"
rm -f "${LOCAL_TMP}"
echo "[5/5] Cleaning up isolated ephemeral sandbox..."
psql -h localhost -U crm_user -d postgres -c "DROP DATABASE ${STAGING_DB};"
rm -f "${TMP_DUMP}"

echo ">>> RESTORE REHEARSAL COMPLETED SUCCESSFULLY. BACKUP INTEGRITY VERIFIED."
echo ">>> AUTOMATED RESTORE TEST PASSED. BACKUP RESTORABILITY CONFIRMED."
```

---

## 6. Step-by-Step Disaster Recovery Playbook
## 5. Step-by-Step Point-In-Time Recovery (PITR) Playbook

### Scenario A: Accidental Table Corruption / Bad Migration Rollback
*Objective: Restore database state to exactly 2 minutes prior to the incident.*
### Incident Scenario: Accidental Table Deletion or Data Corruption
*Target: Restore database to exactly 2 minutes prior to incident timestamp (e.g. `2026-11-23 15:42:00 UTC`).*

1. **Stop Application Traffic:**
1. **Halt Application Traffic:**
   ```bash
   docker-compose -f docker-compose.prod.yml stop web celery_worker
   ```
2. **Determine Target Timestamp:**
   Identify exact UTC timestamp before corruption (e.g., `2026-11-23 14:15:00 UTC`).
3. **Execute Point-In-Time Recovery (PITR) via pgBackRest:**
2. **Stop PostgreSQL Service:**
   ```bash
   systemctl stop postgresql
   ```
3. **Execute Point-In-Time Restore via pgBackRest:**
   ```bash
   pgbackrest --stanza=crm_prod \
     --type=time \
     "--target=2026-11-23 14:15:00" \
     "--target=2026-11-23 15:42:00" \
     --target-action=promote \
     restore
   ```
4. **Start PostgreSQL and Validate Consistency:**
4. **Start PostgreSQL & Verify Consistency:**
   ```bash
   systemctl start postgresql
   psql -U crm_user -d crm_policy_db -c "SELECT count(*) FROM tickets_ticket;"
   psql -U crm_user -d crm_policy_db -c "SELECT count(*), max(created_at) FROM tickets_ticket;"
   ```
5. **Restart Web Applications:**
5. **Resume Application Traffic:**
   ```bash
   docker-compose -f docker-compose.prod.yml up -d
   ```

### Scenario B: Primary Data Center / Host Failure (Total Outage)
*Objective: Spin up CRM in Secondary Region / Host within 60 minutes.*

1. **Provision Secondary Infrastructure:**
   Deploy infrastructure via Terraform / Docker Compose in secondary cloud region.
2. **Restore Database from Latest S3 Backup:**
   Pull latest physical base backup and apply all available WAL logs from the S3 bucket.
3. **Switch DNS Routing:**
   Update Cloudflare DNS records (`api.crm.example.com` and `app.crm.example.com`) to point to secondary IP / Load Balancer.
4. **Verify Application Health:**
   Perform sanity checks via health check endpoint: `curl -I https://api.crm.example.com/api/health/`.
5. **Broadcast Operational Status:**
   Notify stakeholders and resume agent operations.
6. **Post-Recovery Audit:**
   Verify that all tickets, policies, and activities prior to the target timestamp are intact.
