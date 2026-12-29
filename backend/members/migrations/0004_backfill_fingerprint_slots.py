from django.db import migrations
from django.utils import timezone


def backfill_slots(apps, schema_editor):
    Member = apps.get_model("members", "Member")
    FingerprintSlot = apps.get_model("members", "FingerprintSlot")
    EntryLog = apps.get_model("logs", "EntryLog")

    now = timezone.now()
    for member in Member.objects.exclude(hardware_slot__isnull=True).iterator():
        slot = member.hardware_slot
        if not slot or not 1 <= slot <= 127:
            continue
        FingerprintSlot.objects.update_or_create(
            slot_number=slot,
            defaults={
                "status": "OCCUPIED",
                "member": member,
                "source": "HISTORICAL_IMPORT",
                "enrolled_at": member.created_at or now,
            },
        )

    enrolled_slots = (
        EntryLog.objects.filter(status="ENROLLED", hardware_slot__isnull=False)
        .values_list("hardware_slot", flat=True)
        .distinct()
    )
    for slot in enrolled_slots:
        if not 1 <= slot <= 127:
            continue
        if FingerprintSlot.objects.filter(slot_number=slot).exists():
            continue
        FingerprintSlot.objects.create(
            slot_number=slot,
            status="OCCUPIED",
            member=None,
            source="HISTORICAL_IMPORT",
            enrolled_at=now,
        )


class Migration(migrations.Migration):
    dependencies = [
        ("members", "0003_fingerprintslot"),
        ("logs", "0004_entrylog_notification_sent_at"),
    ]

    operations = [
        migrations.RunPython(backfill_slots, migrations.RunPython.noop),
    ]
