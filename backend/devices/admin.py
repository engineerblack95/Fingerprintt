from django.contrib import admin

from .models import Device, DeviceCommand


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = ("device_id", "location_name", "is_online", "last_seen_at", "created_at")
    list_filter = ("is_online",)
    search_fields = ("device_id", "location_name")
    readonly_fields = ("created_at", "updated_at")


@admin.register(DeviceCommand)
class DeviceCommandAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "device",
        "command",
        "status",
        "hardware_slot",
        "requested_by",
        "created_at",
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
