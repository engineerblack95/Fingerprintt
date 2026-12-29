from django.contrib import admin

from audit.admin import AuditedAdminMixin
from audit.models import AuditLog

from .models import Device, DeviceCommand


@admin.register(Device)
class DeviceAdmin(AuditedAdminMixin, admin.ModelAdmin):
    audit_target_type = AuditLog.TargetType.DEVICE
    list_display = ("device_id", "location_name", "is_online", "last_seen_at", "created_at")
    list_filter = ("is_online",)
    search_fields = ("device_id", "location_name")
    readonly_fields = ("created_at", "updated_at")


@admin.register(DeviceCommand)
class DeviceCommandAdmin(AuditedAdminMixin, admin.ModelAdmin):
    audit_target_type = AuditLog.TargetType.COMMAND
    list_display = (
        "id",
        "device",
        "command",
        "status",
        "hardware_slot",
        "requested_by",
        "created_at",
        "expires_at",
        "completed_at",
    )
    list_filter = ("command", "status")
    search_fields = ("device__device_id", "device__location_name")
    readonly_fields = (
        "created_at",
        "delivered_at",
        "completed_at",
        "expires_at",
    )

    def get_readonly_fields(self, request, obj=None):
        # On add, let the administrator choose a deadline. The model default
        # pre-fills a valid value when they leave it alone. Once saved, the
        # deadline is part of the command's audit trail.
        if obj is None:
            return ("created_at", "delivered_at", "completed_at")
        return super().get_readonly_fields(request, obj)
