from datetime import timedelta

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from members.models import Member


def default_command_expiry():
    """Expiry used when a command is created without an explicit deadline.

    The API always supplies one; this keeps Django admin (and shell/import
    paths) from creating a command with a NULL ``expires_at``.
    """
    return timezone.now() + timedelta(seconds=settings.DEVICE_COMMAND_TTL_SECONDS)


class Device(models.Model):
    """A physical fingerprint terminal installed at a location."""

    device_id = models.CharField(max_length=100, unique=True)
    location_name = models.CharField(max_length=150)
    is_online = models.BooleanField(default=False)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["location_name", "device_id"]
        indexes = [
            models.Index(fields=["is_online"]),
            models.Index(fields=["last_seen_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.location_name} ({self.device_id})"

    def mark_seen(self) -> None:
        self.is_online = True
        self.last_seen_at = timezone.now()
        self.save(update_fields=["is_online", "last_seen_at", "updated_at"])


class DeviceCommand(models.Model):
    """A short-lived instruction queued for a terminal's next poll.

    The ESP32 polls for pending commands when idle. ``ENROLL`` triggers the
    same two-step sensor enrollment as the physical button, so an administrator
    can enroll a fingerprint from the dashboard even when that button fails.
    ``DELETE_SLOT`` asks the terminal to remove one AS608 template from sensor
    memory so the dashboard can free assigned or unassigned slots remotely.
    """

    class Command(models.TextChoices):
        ENROLL = "ENROLL", "Enroll fingerprint"
        DELETE_SLOT = "DELETE_SLOT", "Delete fingerprint slot"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Waiting for device"
        DELIVERED = "DELIVERED", "In progress"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"
        EXPIRED = "EXPIRED", "Expired"

    ACTIVE_STATUSES = (Status.PENDING, Status.DELIVERED)
    FINISHED_STATUSES = (Status.COMPLETED, Status.FAILED, Status.EXPIRED)

    device = models.ForeignKey(
        Device, on_delete=models.CASCADE, related_name="commands"
    )
    command = models.CharField(
        max_length=20, choices=Command.choices, default=Command.ENROLL
    )
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="device_commands",
    )
    hardware_slot = models.PositiveSmallIntegerField(null=True, blank=True)
    # Optional explicit sensor slot requested by the administrator. When set,
    # the slot is reserved in FingerprintSlot and the firmware stores the new
    # template there (or fails clearly if the sensor slot is already busy).
    target_slot = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(127)],
    )
    # Optional: when an administrator selects a person before enrolling, the
    # reported sensor slot is assigned to that person so future scans can show
    # the correct MEMBER/VISITOR message on the terminal.
    member = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="device_commands",
    )
    detail = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(default=default_command_expiry)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["device", "status"]),
            models.Index(fields=["expires_at"]),
        ]

    def __str__(self) -> str:
        return (
            f"{self.get_command_display()} for {self.device.device_id} "
            f"({self.effective_status()})"
        )

    def effective_status(self, now=None) -> str:
        """Report an unfinished command as EXPIRED once its TTL has passed."""
        now = now or timezone.now()
        if self.status in self.ACTIVE_STATUSES and self.expires_at <= now:
            return self.Status.EXPIRED
        return self.status
