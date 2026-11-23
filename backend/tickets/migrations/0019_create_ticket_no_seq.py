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
