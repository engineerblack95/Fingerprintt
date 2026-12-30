"""Single source of truth for AS608 slot ownership and conflict checks."""

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.permissions import is_administrator  # noqa: F401 - re-export convenience
from audit.models import AuditLog
from audit.services import record_audit

from .models import FingerprintSlot, FingerprintTemplate, Member

MAX_FINGERPRINT_SLOTS = 127


class SlotConflict(Exception):
    """Raised when a slot is already occupied or reserved by someone else."""

    def __init__(self, slot_number, owner_label="", status=""):
        self.slot_number = slot_number
        self.owner_label = owner_label or "another person"
        self.status = status or "OCCUPIED"
        super().__init__(self.message)

    @property
    def message(self):
        if self.status == FingerprintSlot.Status.RESERVED:
            return (
                f"Slot {self.slot_number} is reserved for an active enrollment "
                "command. Choose another free slot or wait for it to finish."
            )
        return (
            f"Slot {self.slot_number} is already taken by {self.owner_label}. "
            "Choose another free slot or clear that person's slot first."
        )


def slot_owner_label(slot_row=None, member=None):
    if member is not None:
        return member.full_name or member.username
    if slot_row is not None and slot_row.member_id:
        return slot_row.member.full_name or slot_row.member.username
    return "another person"


def get_slot_owner(slot_number, exclude_member_id=None):
    """Return (owner_label, member_or_none, slot_row_or_none, status)."""
    member_qs = Member.objects.filter(hardware_slot=slot_number)
    if exclude_member_id:
        member_qs = member_qs.exclude(pk=exclude_member_id)
    member = member_qs.first()
    row = (
        FingerprintSlot.objects.select_related("member")
        .filter(slot_number=slot_number)
        .first()
    )
    if row is not None:
        if row.status == FingerprintSlot.Status.RESERVED:
            return ("active enrollment command", None, row, row.status)
        if row.member_id and str(row.member_id) != str(exclude_member_id or ""):
            return (slot_owner_label(row), row.member, row, row.status)
        if row.member_id is None and row.status == FingerprintSlot.Status.OCCUPIED:
            return ("an unassigned fingerprint", None, row, row.status)
    if member is not None:
        return (slot_owner_label(member=member), member, row, FingerprintSlot.Status.OCCUPIED)
    return ("", None, row, "")


def assert_slot_available(slot_number, member=None):
    owner, owner_member, row, status = get_slot_owner(
        slot_number, exclude_member_id=getattr(member, "pk", None)
    )
    # A row that belongs to this same member is fine (re-saving unchanged slot).
    if row is not None and member is not None and row.member_id == member.pk:
        return
    if owner:
        raise SlotConflict(slot_number, owner, status or FingerprintSlot.Status.OCCUPIED)


def sync_member_slot(member, previous_slot=None, *, source=None, record=True, actor=None, request=None):
    """Keep FingerprintSlot in sync after a member's hardware_slot changes."""
    if previous_slot and previous_slot != member.hardware_slot:
        if FingerprintSlot.objects.filter(
            slot_number=previous_slot,
            member=member,
            status=FingerprintSlot.Status.OCCUPIED,
        ).exists():
            FingerprintSlot.objects.filter(slot_number=previous_slot, member=member).delete()
            if record:
                record_audit(
                    action=AuditLog.Action.SLOT_RELEASE,
                    target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                    target_id=previous_slot,
                    target_label=f"Slot {previous_slot}",
                    old_value={"slot_number": previous_slot, "member": member.full_name},
                    new_value={"slot_number": previous_slot, "status": "FREE"},
                    reason=f"Slot released from {member.full_name}.",
                    actor=actor,
                    request=request,
                )

    if not member.hardware_slot:
        if FingerprintSlot.objects.filter(member=member).exists():
            FingerprintSlot.objects.filter(member=member).delete()
        return None

    slot = member.hardware_slot
    assert_slot_available(slot, member)

    # Remove any stale row linked to this member under a different slot.
    FingerprintSlot.objects.filter(member=member).exclude(slot_number=slot).delete()
    row, created = FingerprintSlot.objects.update_or_create(
        slot_number=slot,
        defaults={
            "status": FingerprintSlot.Status.OCCUPIED,
            "member": member,
            "device": None,
            "command": None,
            "source": source or FingerprintSlot.Source.MANUAL_ASSIGNMENT,
            "enrolled_at": timezone.now(),
        },
    )
    if record:
        record_audit(
            action=AuditLog.Action.SLOT_TAKE,
            target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
            target_id=slot,
            target_label=f"Slot {slot}",
            old_value=None if created else {"slot_number": slot},
            new_value={
                "slot_number": slot,
                "status": FingerprintSlot.Status.OCCUPIED,
                "member_id": member.pk,
                "member_name": member.full_name,
                "source": row.source,
            },
            reason=f"Slot {slot} assigned to {member.full_name}.",
            actor=actor,
            request=request,
        )
    return row


def release_slot(slot_number, *, member=None, command=None, reason="", actor=None, request=None, record=True):
    qs = FingerprintSlot.objects.filter(slot_number=slot_number)
    if command is not None:
        # Releasing a command reservation must never delete an occupied slot.
        qs = qs.filter(status=FingerprintSlot.Status.RESERVED)
        qs = qs.filter(Q(command=command) | Q(command__isnull=True))
    if member is not None:
        qs = qs.filter(Q(member=member) | Q(member__isnull=True))
    row = qs.first()
    if row is None:
        return False
    old = {
        "slot_number": row.slot_number,
        "status": row.status,
        "member_id": row.member_id,
        "command_id": row.command_id,
    }
    row.delete()
    if record:
        record_audit(
            action=AuditLog.Action.SLOT_RELEASE,
            target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
            target_id=slot_number,
            target_label=f"Slot {slot_number}",
            old_value=old,
            new_value={"slot_number": slot_number, "status": "FREE"},
            reason=reason or f"Slot {slot_number} freed.",
            actor=actor,
            request=request,
        )
    return True


def delete_slot(
    slot_number,
    *,
    actor=None,
    request=None,
    reason="",
    device=None,
    command=None,
    record=True,
):
    """Erase a slot from the database and detach its owner immediately.

    Used when an administrator requests deletion, while the queued
    ``DELETE_SLOT`` device command erases the physical AS608 template on its
    next poll. Removes the registry row, clears ``Member.hardware_slot`` and
    deletes the owner's encrypted template copies so the slot is free across
    the whole system at once. Historical EntryLog rows are intentionally kept
    as the audit record of past access events.
    """
    slot_number = int(slot_number)
    if not 1 <= slot_number <= MAX_FINGERPRINT_SLOTS:
        raise ValueError("Slot must be between 1 and 127.")

    with transaction.atomic():
        row = (
            FingerprintSlot.objects.select_for_update()
            .filter(slot_number=slot_number)
            .first()
        )
        if row is not None and row.status == FingerprintSlot.Status.RESERVED:
            raise SlotConflict(slot_number, "an active enrollment command", row.status)

        members = list(
            Member.objects.select_for_update().filter(hardware_slot=slot_number)
        )
        if (
            row is not None
            and row.member_id
            and row.member not in members
            and row.member.hardware_slot in (None, slot_number)
        ):
            members.append(row.member)

        owner_member = row.member if row is not None and row.member_id else (
            members[0] if members else None
        )
        device_id = (
            row.device.device_id
            if row is not None and row.device_id and row.device is not None
            else device.device_id if device is not None else ""
        )
        old_value = {
            "slot_number": slot_number,
            "status": row.status if row is not None else FingerprintSlot.Status.OCCUPIED,
            "member_id": owner_member.pk if owner_member else None,
            "member_name": owner_member.full_name if owner_member else "",
            "source": row.source if row is not None else "",
            "device_id": device_id,
        }

        templates_deleted = 0
        cleared_members = []
        for member in members:
            deleted_count = FingerprintTemplate.objects.filter(member=member).delete()[0]
            templates_deleted += deleted_count
            update_fields = []
            if member.hardware_slot == slot_number:
                member.hardware_slot = None
                update_fields.append("hardware_slot")
            if update_fields:
                member.updated_at = timezone.now()
                update_fields.append("updated_at")
                member.save(update_fields=update_fields)
            cleared_members.append(member.pk)

        row_deleted = False
        if row is not None:
            row.delete()
            row_deleted = True

        changed = row_deleted or bool(cleared_members)
        new_value = {
            "slot_number": slot_number,
            "status": "FREE",
            "member_ids_cleared": cleared_members,
            "templates_deleted": templates_deleted,
            "sensor_deleted": bool(device is not None or command is not None),
        }
        if record and changed:
            record_audit(
                action=AuditLog.Action.SLOT_DELETE,
                target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                target_id=slot_number,
                target_label=f"Slot {slot_number}",
                old_value=old_value,
                new_value=new_value,
                reason=(
                    reason
                    or f"Fingerprint slot {slot_number} deleted from sensor memory, "
                    "database and member profile."
                ),
                actor=actor,
                request=request,
                metadata={
                    "sensor_deleted": bool(device is not None or command is not None),
                    "command_id": command.pk if command is not None else None,
                    "device_id": device_id,
                },
            )
        return {
            "slot_number": slot_number,
            "deleted": changed,
            "row_deleted": row_deleted,
            "members_cleared": cleared_members,
            "templates_deleted": templates_deleted,
            "old_value": old_value,
            "new_value": new_value,
        }


def reserve_slot(slot_number, command, *, record=True, request=None, actor=None):
    assert_slot_available(slot_number)
    if not 1 <= int(slot_number) <= MAX_FINGERPRINT_SLOTS:
        raise ValueError("Slot must be between 1 and 127.")
    row, _ = FingerprintSlot.objects.update_or_create(
        slot_number=slot_number,
        defaults={
            "status": FingerprintSlot.Status.RESERVED,
            "member": None,
            "device": command.device,
            "command": command,
            "source": FingerprintSlot.Source.REMOTE_DASHBOARD,
            "enrolled_at": timezone.now(),
        },
    )
    if record:
        record_audit(
            action=AuditLog.Action.ENROLL_QUEUE,
            target_type=AuditLog.TargetType.COMMAND,
            target_id=command.pk,
            target_label=f"Command #{command.pk}",
            new_value={
                "slot_number": slot_number,
                "status": row.status,
                "device_id": command.device.device_id,
                "member_id": command.member_id,
            },
            reason=f"Slot {slot_number} reserved for remote enrollment.",
            actor=actor,
            request=request,
        )
    return row


def occupy_slot(
    slot_number,
    *,
    member=None,
    device=None,
    source=FingerprintSlot.Source.PHYSICAL_BUTTON,
    command=None,
    actor=None,
    request=None,
):
    """Mark a slot occupied after the sensor stored a template.

    Raises SlotConflict if the slot is already owned by a different person or
    reserved for another command.
    """
    slot_number = int(slot_number)
    if not 1 <= slot_number <= MAX_FINGERPRINT_SLOTS:
        raise ValueError("Slot must be between 1 and 127.")

    with transaction.atomic():
        row = (
            FingerprintSlot.objects.select_for_update()
            .filter(slot_number=slot_number)
            .first()
        )
        if row is not None:
            if row.status == FingerprintSlot.Status.RESERVED:
                if command is not None and row.command_id == command.pk:
                    pass
                elif row.command_id not in (None, getattr(command, "pk", None)):
                    raise SlotConflict(slot_number, "an active enrollment command", row.status)
            else:
                same_command = command is not None and row.command_id == command.pk
                same_member = member is not None and row.member_id == member.pk
                if not (same_command or same_member):
                    if row.member_id:
                        owner = slot_owner_label(row)
                    elif row.member is not None:
                        owner = slot_owner_label(member=row.member)
                    else:
                        owner = "an unassigned fingerprint"
                    raise SlotConflict(slot_number, owner, row.status)

        # Also check the legacy member link if no registry row exists yet.
        owner_qs = Member.objects.filter(hardware_slot=slot_number)
        if member is not None:
            owner_qs = owner_qs.exclude(pk=member.pk)
        owner_member = owner_qs.first()
        if owner_member is not None:
            raise SlotConflict(slot_number, slot_owner_label(member=owner_member), "OCCUPIED")

        if member is not None and member.hardware_slot and member.hardware_slot != slot_number:
            # The member already owns a different slot; prevent a second slot.
            raise SlotConflict(
                slot_number,
                f"{slot_owner_label(member=member)} (already on slot {member.hardware_slot})",
                "OCCUPIED",
            )

        assigned_member = member or (row.member if row is not None else None)
        new_row, created = FingerprintSlot.objects.update_or_create(
            slot_number=slot_number,
            defaults={
                "status": FingerprintSlot.Status.OCCUPIED,
                "member": assigned_member,
                "device": device,
                "command": command if command is not None else None,
                "source": source,
                "enrolled_at": timezone.now(),
            },
        )

        previous = None
        if member is not None and member.hardware_slot != slot_number:
            previous = member.hardware_slot
            Member.objects.filter(pk=member.pk).update(hardware_slot=slot_number)
            member.hardware_slot = slot_number
        if member is not None:
            # Remove any reservation/duplicate row keyed to this member elsewhere.
            FingerprintSlot.objects.filter(member=member).exclude(slot_number=slot_number).delete()

        record_audit(
            action=AuditLog.Action.ENROLL_SUCCESS if (command is not None or source != FingerprintSlot.Source.MANUAL_ASSIGNMENT) else AuditLog.Action.SLOT_TAKE,
            target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
            target_id=slot_number,
            target_label=f"Slot {slot_number}",
            old_value={"slot_number": slot_number, "member_id": member.pk if member else None} if previous else None,
            new_value={
                "slot_number": slot_number,
                "status": FingerprintSlot.Status.OCCUPIED,
                "member_id": assigned_member.pk if assigned_member else None,
                "member_name": assigned_member.full_name if assigned_member else "",
                "device_id": device.device_id if device is not None else "",
                "command_id": command.pk if command is not None else None,
                "source": new_row.source,
            },
            reason=(
                f"Fingerprint enrolled in slot {slot_number}"
                + (f" for {assigned_member.full_name}." if assigned_member else " (unassigned).")
            ),
            actor=actor,
            request=request,
        )
        return new_row


def slot_summary():
    occupied_rows = list(
        FingerprintSlot.objects.filter(status=FingerprintSlot.Status.OCCUPIED)
        .select_related("member", "device")
        .order_by("slot_number")
    )
    rows_by_slot = {row.slot_number: row for row in occupied_rows}
    members_by_slot = {
        member.hardware_slot: member
        for member in Member.objects.exclude(hardware_slot__isnull=True)
    }
    reserved_count = FingerprintSlot.objects.filter(
        status=FingerprintSlot.Status.RESERVED
    ).count()

    # Include both registry rows and any legacy Member.hardware_slot values that
    # were not backfilled, so every taken slot can be inspected and deleted.
    occupied_items = []
    for number in sorted(set(rows_by_slot) | set(members_by_slot)):
        row = rows_by_slot.get(number)
        member = members_by_slot.get(number) or (
            row.member if row is not None and row.member_id else None
        )
        enrolled_at = (
            row.enrolled_at
            if row is not None and row.enrolled_at
            else member.updated_at if member is not None else None
        )
        occupied_items.append(
            {
                "slot_number": number,
                "status": FingerprintSlot.Status.OCCUPIED,
                "source": (
                    row.source
                    if row is not None
                    else FingerprintSlot.Source.MANUAL_ASSIGNMENT
                ),
                "member_id": member.pk if member is not None else None,
                "member_name": (
                    (member.full_name or member.username)
                    if member is not None
                    else "Unassigned"
                ),
                "device_id": (
                    row.device.device_id
                    if row is not None and row.device_id and row.device is not None
                    else ""
                ),
                "enrolled_at": enrolled_at.isoformat() if enrolled_at else None,
            }
        )

    occupied = len(occupied_items)
    available = max(0, MAX_FINGERPRINT_SLOTS - occupied - reserved_count)
    recent = sorted(
        occupied_items,
        key=lambda item: item["enrolled_at"] or "",
        reverse=True,
    )[:5]
    return {
        "total": MAX_FINGERPRINT_SLOTS,
        "occupied": occupied,
        "reserved": reserved_count,
        "available": available,
        "percent_used": round((occupied / MAX_FINGERPRINT_SLOTS) * 100, 1),
        "last_updated": timezone.now().isoformat(),
        "recent": recent,
        "occupied_slots": occupied_items,
    }
