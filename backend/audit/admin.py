from django.contrib import admin

from .models import AuditLog
from .services import record_audit, snapshot_instance


class AuditedAdminMixin:
    """Record create/update/delete actions performed through Django admin.

    Dashboard/API write paths already emit domain-specific audit rows. This
    mixin covers actions made directly in Django admin (for example manually
    adding entry logs, editing members or changing accounts) so the audit trail
    captures every change regardless of where it was made.
    """

    audit_target_type = AuditLog.TargetType.SYSTEM
    audit_exclude_fields = ()

    def audit_snapshot(self, obj):
        return snapshot_instance(obj, exclude=self.audit_exclude_fields)

    def audit_label(self, obj):
        return str(obj)

    def _record_admin_action(
        self,
        request,
        action,
        *,
        target_id,
        target_label,
        model_label,
        old_value=None,
        new_value=None,
        changed_fields=None,
    ):
        verb = {
            AuditLog.Action.CREATE: "Created",
            AuditLog.Action.UPDATE: "Updated",
            AuditLog.Action.DELETE: "Deleted",
        }.get(action, action.title())
        record_audit(
            action=action,
            actor=getattr(request, "user", None),
            request=request,
            target_type=self.audit_target_type,
            target_id=target_id,
            target_label=target_label,
            old_value=old_value,
            new_value=new_value,
            reason=f"{verb} {model_label} via Django admin.",
            metadata={
                "via": "django_admin",
                "model": model_label,
                "changed_fields": list(changed_fields or []),
            },
        )

    def save_model(self, request, obj, form, change):
        old_value = None
        if change and obj.pk:
            existing = obj.__class__._default_manager.filter(pk=obj.pk).first()
            if existing is not None:
                old_value = self.audit_snapshot(existing)
        super().save_model(request, obj, form, change)
        new_value = self.audit_snapshot(obj)
        self._record_admin_action(
            request,
            AuditLog.Action.UPDATE if change else AuditLog.Action.CREATE,
            target_id=obj.pk,
            target_label=self.audit_label(obj),
            model_label=obj._meta.label_lower,
            old_value=old_value,
            new_value=new_value,
            changed_fields=getattr(form, "changed_data", []),
        )

    def delete_model(self, request, obj):
        target_id = obj.pk
        target_label = self.audit_label(obj)
        old_value = self.audit_snapshot(obj)
        model_label = obj._meta.label_lower
        super().delete_model(request, obj)
        self._record_admin_action(
            request,
            AuditLog.Action.DELETE,
            target_id=target_id,
            target_label=target_label,
            model_label=model_label,
            old_value=old_value,
        )

    def delete_queryset(self, request, queryset):
        pending = [
            (
                obj.pk,
                self.audit_label(obj),
                self.audit_snapshot(obj),
                obj._meta.label_lower,
            )
            for obj in queryset
        ]
        super().delete_queryset(request, queryset)
        for target_id, target_label, old_value, model_label in pending:
            self._record_admin_action(
                request,
                AuditLog.Action.DELETE,
                target_id=target_id,
                target_label=target_label,
                model_label=model_label,
                old_value=old_value,
            )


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
