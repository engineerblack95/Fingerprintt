from django.db import migrations


def backfill_admin_actions(apps, schema_editor):
    """Copy existing Django admin LogEntry rows into the immutable audit trail.

    Before the audited-admin mixin existed, changes made directly in Django
    admin (entry logs, members, roles, accounts, etc.) were only stored in
    django_admin_log and never appeared on the dashboard Audit trail page.
    """
    LogEntry = apps.get_model("admin", "LogEntry")
    AuditLog = apps.get_model("audit", "AuditLog")
    User = apps.get_model("accounts", "User")

    action_map = {1: "CREATE", 2: "UPDATE", 3: "DELETE"}
    target_map = {
        "member": "MEMBER",
        "fingerprintslot": "FINGERPRINT_SLOT",
        "fingerprinttemplate": "MEMBER",
        "device": "DEVICE",
        "devicecommand": "COMMAND",
        "entrylog": "ENTRY_LOG",
        "user": "USER",
        "auditlog": "SYSTEM",
    }

    user_labels = {}
    for user in User.objects.all().only(
        "id", "username", "first_name", "last_name"
    ):
        full_name = f"{user.first_name} {user.last_name}".strip()
        user_labels[user.id] = full_name or user.username

    entries = LogEntry.objects.select_related("content_type").order_by("action_time")
    for entry in entries:
        action = action_map.get(int(entry.action_flag))
        if not action:
            continue
        model_name = ""
        if entry.content_type_id and entry.content_type is not None:
            model_name = (entry.content_type.model or "").lower()
        target_type = target_map.get(model_name, "SYSTEM")
        target_id = str(entry.object_id or "")[:64]
        target_label = str(entry.object_repr or "")[:200]
        timestamp = entry.action_time

        already_recorded = AuditLog.objects.filter(
            timestamp=timestamp,
            action=action,
            target_type=target_type,
            target_id=target_id,
            actor_user_id=entry.user_id,
        ).exists()
        if already_recorded:
            continue

        AuditLog.objects.create(
            timestamp=timestamp,
            actor_type="USER",
            actor_user_id=entry.user_id,
            actor_label=(user_labels.get(entry.user_id) or "")[:150],
            action=action,
            target_type=target_type,
            target_id=target_id,
            target_label=target_label,
            outcome="SUCCESS",
            source_ip="",
            source_device_id="",
            source_channel="DJANGO_ADMIN",
            old_value=None,
            new_value=None,
            reason=f"Recorded from Django admin history ({model_name or 'object'} {action.lower()}).",
            metadata={
                "via": "django_admin",
                "backfilled_from_admin_log": True,
                "content_type": model_name,
                "change_message": entry.change_message or "",
            },
        )


def reverse_noop(apps, schema_editor):
    # Backfilled history is immutable and intentionally retained on rollback.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("audit", "0002_auditlog_target_type_choices"),
        ("admin", "0003_logentry_add_action_flag_choices"),
    ]

    operations = [
        migrations.RunPython(backfill_admin_actions, reverse_noop),
    ]
