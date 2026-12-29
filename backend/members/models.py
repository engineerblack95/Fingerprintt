import uuid
from pathlib import Path

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


def member_photo_upload_to(instance, filename: str) -> str:
    extension = Path(filename).suffix.lower() or ".jpg"
    return f"members/{instance.username}/{uuid.uuid4().hex}{extension}"


class Member(models.Model):
    """A registered member of the household/organisation or a pre-enrolled visitor."""

    class Role(models.TextChoices):
        MEMBER = "MEMBER", "Member"
        VISITOR = "VISITOR", "Visitor"

    username = models.CharField(max_length=64, unique=True)
    full_name = models.CharField(max_length=150)
    phone_number = models.CharField(max_length=32)
    email = models.EmailField()
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.MEMBER)
    # Links this person to the AS608 slot that holds their fingerprint. The
    # device only knows slot numbers, so this is what lets the terminal show the
    # correct member/visitor message after a local match.
    hardware_slot = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        unique=True,
        validators=[MinValueValidator(1), MaxValueValidator(127)],
        help_text="AS608 sensor slot (1-127) holding this person's fingerprint.",
    )
    photo = models.ImageField(upload_to=member_photo_upload_to)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["role", "is_active"]),
            models.Index(fields=["email"]),
            models.Index(fields=["full_name"]),
            models.Index(fields=["hardware_slot"]),
        ]

    def __str__(self) -> str:
        return f"{self.full_name} ({self.username})"

    @property
    def is_visitor(self) -> bool:
        return self.role == self.Role.VISITOR


class FingerprintSlot(models.Model):
    """Database registry of occupied/reserved AS608 fingerprint slots (1-127).

    The physical sensor can hold templates independently of the dashboard, so
    this table is the authoritative record of which slots are taken, reserved
    or free. ``Member.hardware_slot`` remains the quick link on the profile and
    is kept in sync with this registry.
    """

    class Status(models.TextChoices):
        OCCUPIED = "OCCUPIED", "Occupied"
        RESERVED = "RESERVED", "Reserved"

    class Source(models.TextChoices):
        PHYSICAL_BUTTON = "PHYSICAL_BUTTON", "Physical button"
        REMOTE_DASHBOARD = "REMOTE_DASHBOARD", "Remote dashboard"
        MANUAL_ASSIGNMENT = "MANUAL_ASSIGNMENT", "Manual assignment"
        HISTORICAL_IMPORT = "HISTORICAL_IMPORT", "Historical import"
        API = "API", "Device API"

    slot_number = models.PositiveSmallIntegerField(
        primary_key=True,
        validators=[MinValueValidator(1), MaxValueValidator(127)],
        help_text="AS608 sensor slot number (1-127).",
    )
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.OCCUPIED
    )
    member = models.OneToOneField(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="slot_assignment",
    )
    device = models.ForeignKey(
        "devices.Device",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="slot_assignments",
    )
    command = models.ForeignKey(
        "devices.DeviceCommand",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="slot_reservations",
    )
    source = models.CharField(
        max_length=20, choices=Source.choices, default=Source.MANUAL_ASSIGNMENT
    )
    enrolled_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["slot_number"]
        indexes = [
            models.Index(fields=["status"]),
            models.Index(fields=["member"]),
        ]

    def __str__(self) -> str:
        owner = self.member.full_name if self.member_id else "Unassigned"
        return f"Slot {self.slot_number} · {self.status} · {owner}"


class FingerprintTemplate(models.Model):
    """Encrypted fingerprint template. Raw images are never stored."""

    class SyncStatus(models.TextChoices):
        PENDING = "PENDING", "Pending"
        SYNCED = "SYNCED", "Synced"

    member = models.ForeignKey(
        Member, on_delete=models.CASCADE, related_name="fingerprints"
    )
    template_data = models.BinaryField()
    sync_status = models.CharField(
        max_length=10, choices=SyncStatus.choices, default=SyncStatus.PENDING
    )
    last_synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["member", "sync_status"]),
            models.Index(fields=["sync_status"]),
        ]

    def __str__(self) -> str:
        return f"Template #{self.pk} for {self.member.full_name} ({self.sync_status})"

    def mark_synced(self) -> None:
        self.sync_status = self.SyncStatus.SYNCED
        self.last_synced_at = timezone.now()
        self.save(update_fields=["sync_status", "last_synced_at", "updated_at"])
