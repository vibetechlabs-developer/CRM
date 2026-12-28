# WhatsApp inbox integration

Tasks 1–3 are implemented locally. The dated PDF records local implementation on 2026-12-28. Task 4 remains pending the inbox team's readiness message and server access. No production deployment or secret generation has been performed.

## CRM configuration

Set `WA_INBOX_API_KEY`, `WA_WEBHOOK_SECRET`, and `WA_WEBHOOK_URL` in the CRM environment when the inbox is ready. The URL supplied in the task is `https://chats.ferilkapadiainsaurancebroker.com/api/crm/events`. Keep the two secrets distinct and share them securely with the inbox operator. Leave the URL and secrets unset until activation.

The inbox calls `GET /api/wa/open-request` with `X-Api-Key`, `phone`, and `reason`. Reasons are `new_insurance`, `renewal`, `address_change`, and `urgent_request`. Successful lookups return HTTP 200 with the newest open ticket or `{"open": false}`. Authentication and input errors return 401 and 400 respectively.

Public form submissions store the link reference and phone snapshot. Created and closed events are written to the database and signed over the exact JSON bytes with HMAC-SHA256. Delivery starts after commit in a background thread. A separate worker must run every minute to recover interrupted deliveries and retry failures. Six attempts are scheduled, including a final attempt at 24 hours. Monitor `InboxEvent` rows with `failed_at` set. The receiver should tolerate duplicate delivery after a timeout.

## Activation after the readiness message

1. Back up the CRM database and review the migration plan. Apply the CRM migrations with `python manage.py migrate` from the backend directory. The migrations backfill phone lookup keys and request reasons. Review legacy tickets whose urgent or customer issue classification was never recorded.
2. Generate two distinct secrets on the server using `openssl rand -hex 32` twice. Place the first in the CRM's `WA_INBOX_API_KEY` and the inbox's `CRM_API_KEY`. Place the second in the CRM's `WA_WEBHOOK_SECRET` and the inbox's `CRM_WEBHOOK_SECRET`. Configure the CRM webhook URL above.
3. In `/var/www/chats/.env`, set `CRM_BASE_URL=https://ferilkapadiainsaurancebroker.com`, `CRM_FORM_PHONE_PARAM=phone`, and the four `CRM_FORM_URL_*` values to the public URLs in the task. Set the API key and webhook secret as above. Add the Meta keys when the inbox team supplies them.
4. As the `chats` user in `/var/www/chats`, follow the inbox deployment sequence in the task: maintenance mode, pull, Composer install, Node build, migrations, optimization, queue and Reverb restart, then bring the app up. Verify `systemctl is-active chats-queue chats-reverb` and `sudo crontab -u chats -l`.
5. Schedule `python manage.py deliver_inbox_events` every minute in the CRM backend environment. Use the production Python executable and working directory. Review any pending outbox events before enabling delivery. Include the inbox database and `/var/www/chats/storage/app` in daily backups.
6. Verify an authenticated lookup for each reason, a public form submission with a reference, and a signed close event. Confirm the inbox receives HTTP 200 and the customer receives one notification. Check lookup latency on production traffic against the two-second target.

## Local verification

From `backend`, set `DJANGO_SETTINGS_MODULE=backend.inbox_test_settings` and `INBOX_SQLITE_SYNC_TICKETS=1`, then run `python manage.py test tickets.test_inbox`. SQLite tests create current ticket tables directly because historical migrations use PostgreSQL sequence SQL. Run `python manage.py makemigrations --check --dry-run` without the SQLite sync flag to check migration state. Production PostgreSQL migration and live delivery still require server verification.
