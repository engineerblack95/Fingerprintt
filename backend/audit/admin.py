from django.contrib import admin

from .models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = (
        "timestamp",
        "actor_type",
        "actor_label",
        "action",
        "target_type",
        "target_label",
        "outcome",
        "source_channel",
    )
    list_filter = ("actor_type", "action", "outcome", "target_type", "source_channel")
    search_fields = (
        "actor_label",
        "target_label",
        "target_id",
        "source_device_id",
        "source_ip",
        "reason",
    )
    readonly_fields = tuple(
        field.name for field in AuditLog._meta.fields
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
