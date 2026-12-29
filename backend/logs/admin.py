from django.contrib import admin

from audit.admin import AuditedAdminMixin
from audit.models import AuditLog

from .models import EntryLog


@admin.register(EntryLog)
class EntryLogAdmin(AuditedAdminMixin, admin.ModelAdmin):
    audit_target_type = AuditLog.TargetType.ENTRY_LOG
    list_display = (
        "timestamp",
        "status",
        "member",
        "member_name",
        "hardware_slot",
        "device",
        "synced_from_device",
        "notification_sent_at",
    )
    list_filter = ("status", "synced_from_device", "device")
    search_fields = (
        "member__full_name",
        "member__username",
        "member_name",
        "member_username",
        "device__location_name",
    )
    date_hierarchy = "timestamp"
    readonly_fields = ("created_at", "notification_sent_at")
    ordering = ("-timestamp",)
