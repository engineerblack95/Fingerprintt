from django.conf import settings
from django.db import models
from django.utils import timezone


class AuditLog(models.Model):
    """Immutable record of who did what, to which target, and with what outcome."""

    class ActorType(models.TextChoices):
        USER = "USER", "User"
        DEVICE = "DEVICE", "Device"
        SYSTEM = "SYSTEM", "System"

    class Action(models.TextChoices):
        CREATE = "CREATE", "Create"
        UPDATE = "UPDATE", "Update"
        DELETE = "DELETE", "Delete"
        LOGIN = "LOGIN", "Login"
        LOGIN_FAILED = "LOGIN_FAILED", "Login failed"
        REGISTER = "REGISTER", "Account registered"
        PASSWORD_RESET = "PASSWORD_RESET", "Password reset"
        GRANT = "GRANT", "Access granted"
        DENY = "DENY", "Access denied"
        ENROLL_QUEUE = "ENROLL_QUEUE", "Enrollment queued"
        ENROLL_START = "ENROLL_START", "Enrollment started"
        ENROLL_SUCCESS = "ENROLL_SUCCESS", "Enrollment succeeded"
        ENROLL_FAIL = "ENROLL_FAIL", "Enrollment failed"
        SLOT_TAKE = "SLOT_TAKE", "Slot occupied"
        SLOT_RELEASE = "SLOT_RELEASE", "Slot released"
        SLOT_DELETE_QUEUE = "SLOT_DELETE_QUEUE", "Slot deletion queued"
        SLOT_DELETE = "SLOT_DELETE", "Slot deleted"
        SLOT_CONFLICT = "SLOT_CONFLICT", "Slot conflict"
        COMMAND_CLAIM = "COMMAND_CLAIM", "Command claimed"
        COMMAND_RESULT = "COMMAND_RESULT", "Command result"
        SETTING_CHANGE = "SETTING_CHANGE", "Setting changed"

    class TargetType(models.TextChoices):
        MEMBER = "MEMBER", "Member"
        FINGERPRINT_SLOT = "FINGERPRINT_SLOT", "Fingerprint slot"
        DEVICE = "DEVICE", "Device"
        COMMAND = "COMMAND", "Device command"
        ENTRY_LOG = "ENTRY_LOG", "Entry log"
        USER = "USER", "User account"
        SETTING = "SETTING", "Setting"
        AUTH = "AUTH", "Authentication"
        SYSTEM = "SYSTEM", "System"

    class Outcome(models.TextChoices):
        SUCCESS = "SUCCESS", "Success"
        FAILURE = "FAILURE", "Failure"
        DENIED = "DENIED", "Denied"
        ERROR = "ERROR", "Error"

    class SourceChannel(models.TextChoices):
        WEB_DASHBOARD = "WEB_DASHBOARD", "Web dashboard"
        DEVICE_API = "DEVICE_API", "Device API"
        DJANGO_ADMIN = "DJANGO_ADMIN", "Django admin"
        SYSTEM = "SYSTEM", "System"
        API = "API", "API"

    timestamp = models.DateTimeField(default=timezone.now, db_index=True)
    actor_type = models.CharField(
        max_length=10, choices=ActorType.choices, default=ActorType.USER
    )
    actor_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    actor_label = models.CharField(max_length=150, blank=True, default="")

    action = models.CharField(max_length=32, choices=Action.choices)
    target_type = models.CharField(
        max_length=24, choices=TargetType.choices, blank=True, default=""
    )
    target_id = models.CharField(max_length=64, blank=True, default="")
    target_label = models.CharField(max_length=200, blank=True, default="")

    outcome = models.CharField(
        max_length=12, choices=Outcome.choices, default=Outcome.SUCCESS
    )
    source_ip = models.CharField(max_length=64, blank=True, default="")
    source_device_id = models.CharField(max_length=100, blank=True, default="")
    source_channel = models.CharField(
        max_length=20, choices=SourceChannel.choices, default=SourceChannel.API
    )

    old_value = models.JSONField(null=True, blank=True)
    new_value = models.JSONField(null=True, blank=True)
    reason = models.CharField(max_length=500, blank=True, default="")
    metadata = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ["-timestamp", "-id"]
        indexes = [
            models.Index(fields=["action", "outcome"]),
            models.Index(fields=["actor_type", "timestamp"]),
            models.Index(fields=["target_type", "target_id"]),
            models.Index(fields=["source_channel", "timestamp"]),
        ]

    def __str__(self) -> str:
        who = self.actor_label or self.actor_type
        target = f"{self.target_type} {self.target_label or self.target_id}".strip()
        return f"{who} · {self.action} · {target} · {self.outcome}"
