import base64
import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsAdministrator
from audit.models import AuditLog
from audit.services import record_audit
from logs.models import EntryLog
from logs.serializers import EntryLogSerializer
from logs.services import record_entry
from members.crypto import InvalidToken, decrypt_template
from members.models import FingerprintSlot, FingerprintTemplate, Member
from members.slots import (
    MAX_FINGERPRINT_SLOTS,
    SlotConflict,
    delete_slot,
    get_slot_owner,
    occupy_slot,
    release_slot,
    reserve_slot,
)

from .authentication import DeviceAPIKeyAuthentication, IsDeviceAuthenticated
from .models import Device, DeviceCommand
from .serializers import (
    DeviceCommandDeliverySerializer,
    DeviceCommandPollSerializer,
    DeviceCommandResultSerializer,
    DeviceCommandSerializer,
    DeviceEventSerializer,
    DeviceSerializer,
    HeartbeatSerializer,
    TemplateSyncQuerySerializer,
)
from .utils import is_device_online

logger = logging.getLogger(__name__)


def _release_enroll_reservation(command, reason: str) -> None:
    """Only enrollment commands reserve a slot; never release an occupied slot."""
    if command.command == DeviceCommand.Command.ENROLL and command.target_slot:
        release_slot(command.target_slot, command=command, reason=reason)


def _expire_command(command: DeviceCommand, now) -> None:
    command.status = DeviceCommand.Status.EXPIRED
    command.completed_at = now
    command.save(update_fields=["status", "completed_at"])
    _release_enroll_reservation(
        command,
        f"Reservation released because command #{command.pk} expired.",
    )


def _lcd_text(log: EntryLog) -> tuple[str, str, str, str]:
    """Role-aware text the terminal can display immediately after a scan."""
    if log.status == EntryLog.Status.UNKNOWN:
        return "UNKNOWN", "Unknown / Intruder", "UNKNOWN PERSON", "Access denied"
    if log.status == EntryLog.Status.ENROLLED:
        slot = log.hardware_slot or "?"
        return "ENROLLED", "Hardware enrolled", "ENROLLED OK", f"Slot {slot}"

    role = log.member_role or (log.member.role if log.member else "")
    role_label = dict(EntryLog.Status.choices).get(role, "Member")
    name = log.display_member_name
    first_name = name.split()[0] if name else "Welcome"
    line1 = "VISITOR ACCESS" if role == EntryLog.Status.VISITOR else "MEMBER ACCESS"
    line2 = f"Welcome {first_name}"[:16]
    return role, role_label, line1, line2


class DeviceEventView(APIView):
    """POST /api/device/event/ - device reports a local match result."""

    authentication_classes = [DeviceAPIKeyAuthentication]
    permission_classes = [IsDeviceAuthenticated]

    def post(self, request):
        serializer = DeviceEventSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        device = data["device"]

        if data["status"] == EntryLog.Status.ENROLLED:
            slot = data.get("hardware_slot")
            now = timezone.now()
            # A remote-enrollment command may be running. The event confirms
            # the sensor stored a template, but the slot only becomes occupied
            # when the command result confirms success (or immediately for a
            # physical-button enrollment, which has no command).
            active_command = (
                DeviceCommand.objects.filter(
                    device=device,
                    command=DeviceCommand.Command.ENROLL,
                    status=DeviceCommand.Status.DELIVERED,
                )
                .select_related("member")
                .order_by("-created_at")
                .first()
            )
            if active_command is not None and active_command.expires_at <= now:
                _expire_command(active_command, now)
                # The template was created for a remote command that is no
                # longer valid. Do not occupy the slot; the firmware receives
                # this rejection and removes the template from sensor memory.
                return Response(
                    {
                        "detail": (
                            "The enrollment command expired before the fingerprint "
                            "could be confirmed. The slot was not taken."
                        ),
                        "slot_conflict": True,
                    },
                    status=status.HTTP_409_CONFLICT,
                )
            try:
                if active_command is not None:
                    row = FingerprintSlot.objects.filter(slot_number=slot).first()
                    own_reservation = (
                        row is not None
                        and row.status == FingerprintSlot.Status.RESERVED
                        and row.command_id == active_command.pk
                    )
                    if not own_reservation:
                        owner, _owner_member, _row, slot_status = get_slot_owner(slot)
                        if owner:
                            raise SlotConflict(
                                slot,
                                owner,
                                slot_status or FingerprintSlot.Status.OCCUPIED,
                            )
                    if (
                        active_command.member is not None
                        and active_command.member.hardware_slot
                        and active_command.member.hardware_slot != slot
                    ):
                        raise SlotConflict(
                            slot,
                            f"{active_command.member.full_name} (already on slot "
                            f"{active_command.member.hardware_slot})",
                            FingerprintSlot.Status.OCCUPIED,
                        )
                    active_command.hardware_slot = slot
                    active_command.save(update_fields=["hardware_slot"])
                else:
                    occupy_slot(
                        slot,
                        device=device,
                        source=FingerprintSlot.Source.PHYSICAL_BUTTON,
                        request=request,
                    )
            except SlotConflict as exc:
                record_audit(
                    action=AuditLog.Action.SLOT_CONFLICT,
                    outcome=AuditLog.Outcome.DENIED,
                    actor_type=AuditLog.ActorType.DEVICE,
                    actor_label=device.device_id,
                    source_device_id=device.device_id,
                    source_channel=AuditLog.SourceChannel.DEVICE_API,
                    request=request,
                    target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                    target_id=slot,
                    target_label=f"Slot {slot}",
                    old_value={"slot_number": slot},
                    new_value={"slot_number": slot, "device_id": device.device_id},
                    reason=exc.message,
                )
                return Response(
                    {"detail": exc.message, "slot_conflict": True},
                    status=status.HTTP_409_CONFLICT,
                )

        log = record_entry(
            device=device,
            status=data["status"],
            member=data["member"],
            hardware_slot=data.get("hardware_slot"),
            timestamp=data["timestamp"],
            synced_from_device=data["synced_from_device"],
        )

        if log.status != EntryLog.Status.ENROLLED:
            is_grant = log.status in (
                EntryLog.Status.MEMBER,
                EntryLog.Status.VISITOR,
            )
            who = log.display_member_name if is_grant else "Unknown person"
            record_audit(
                action=AuditLog.Action.GRANT if is_grant else AuditLog.Action.DENY,
                outcome=AuditLog.Outcome.SUCCESS if is_grant else AuditLog.Outcome.DENIED,
                actor_type=AuditLog.ActorType.DEVICE,
                actor_label=device.device_id,
                source_device_id=device.device_id,
                source_channel=AuditLog.SourceChannel.DEVICE_API,
                request=request,
                target_type=(
                    AuditLog.TargetType.MEMBER if log.member_id else AuditLog.TargetType.DEVICE
                ),
                target_id=log.member_id or device.pk,
                target_label=who if is_grant else device.location_name,
                new_value={
                    "status": log.status,
                    "member_id": log.member_id,
                    "member_name": log.member_name,
                    "hardware_slot": log.hardware_slot,
                    "device_id": device.device_id,
                    "timestamp": log.timestamp.isoformat(),
                },
                reason=(
                    f"{log.get_status_display()} access reported by {device.location_name}."
                    if is_grant
                    else f"Unknown fingerprint reported by {device.location_name}."
                ),
            )

        role, role_label, lcd_line1, lcd_line2 = _lcd_text(log)
        payload = {
            **EntryLogSerializer(log).data,
            "role": role,
            "role_display": role_label,
            "lcd_line1": lcd_line1,
            "lcd_line2": lcd_line2,
        }

        # Hardware enrollment is an informational system event, not an access
        # attempt, so it returns 200 OK instead of 201 Created.
        response_status = (
            status.HTTP_200_OK
            if data["status"] == EntryLog.Status.ENROLLED
            else status.HTTP_201_CREATED
        )
        return Response(payload, status=response_status)


class DeviceHeartbeatView(APIView):
    """POST /api/device/heartbeat/ - device reports that it is alive."""

    authentication_classes = [DeviceAPIKeyAuthentication]
    permission_classes = [IsDeviceAuthenticated]

    def post(self, request):
        serializer = HeartbeatSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        device = Device.objects.filter(
            device_id=serializer.validated_data["device_id"]
        ).first()
        if device is None:
            return Response(
                {"detail": "Unknown device_id. Register the device first."},
                status=status.HTTP_404_NOT_FOUND,
            )
        device.mark_seen()
        return Response(
            {
                "status": "ok",
                "device_id": device.device_id,
                "server_time": timezone.now().isoformat(),
            }
        )


class DeviceTemplateSyncView(APIView):
    """GET /api/device/templates/sync/ - fetch latest templates for local matching.

    Templates are decrypted only in memory and sent over the authenticated
    channel. They are base64-encoded binary templates - never images.
    """

    authentication_classes = [DeviceAPIKeyAuthentication]
    permission_classes = [IsDeviceAuthenticated]

    def get(self, request):
        query = TemplateSyncQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data

        device = Device.objects.filter(device_id=data["device_id"]).first()
        if device is None:
            return Response(
                {"detail": "Unknown device_id. Register the device first."},
                status=status.HTTP_404_NOT_FOUND,
            )

        queryset = FingerprintTemplate.objects.select_related("member").filter(
            member__is_active=True
        )
        since = data.get("since")
        if since:
            queryset = queryset.filter(updated_at__gt=since)

        templates = []
        synced_ids = []
        failed = 0
        for template in queryset:
            try:
                raw = decrypt_template(template.template_data)
            except (InvalidToken, ValueError):
                failed += 1
                logger.error(
                    "Could not decrypt fingerprint template %s for member %s",
                    template.pk,
                    template.member_id,
                )
                continue

            templates.append(
                {
                    "template_id": template.pk,
                    "member_id": template.member_id,
                    "username": template.member.username,
                    "full_name": template.member.full_name,
                    "role": template.member.role,
                    "hardware_slot": template.member.hardware_slot,
                    "template_data": base64.b64encode(raw).decode("ascii"),
                    "updated_at": template.updated_at.isoformat(),
                }
            )
            synced_ids.append(template.pk)

        now = timezone.now()
        if synced_ids:
            FingerprintTemplate.objects.filter(pk__in=synced_ids).update(
                sync_status=FingerprintTemplate.SyncStatus.SYNCED,
                last_synced_at=now,
                updated_at=now,
            )

        device.mark_seen()

        return Response(
            {
                "count": len(templates),
                "failed": failed,
                "server_time": now.isoformat(),
                "templates": templates,
            }
        )


class DeviceCommandPollView(APIView):
    """POST /api/device/commands/ - claim a queued dashboard command.

    The terminal polls this endpoint while idle. Claiming a command marks it
    DELIVERED atomically so one dashboard click triggers one enrollment.
    """

    authentication_classes = [DeviceAPIKeyAuthentication]
    permission_classes = [IsDeviceAuthenticated]

    def post(self, request):
        serializer = DeviceCommandPollSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        now = timezone.now()

        with transaction.atomic():
            device = (
                Device.objects.select_for_update()
                .filter(device_id=serializer.validated_data["device_id"])
                .first()
            )
            if device is None:
                return Response(
                    {"detail": "Unknown device_id. Register the device first."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            expired = list(
                DeviceCommand.objects.filter(
                    device=device,
                    status__in=DeviceCommand.ACTIVE_STATUSES,
                    expires_at__lte=now,
                )
            )
            for expired_command in expired:
                _expire_command(expired_command, now)

            command = (
                DeviceCommand.objects.select_for_update()
                .filter(
                    device=device,
                    status=DeviceCommand.Status.PENDING,
                    expires_at__gt=now,
                )
                .order_by("created_at")
                .first()
            )
            if command is not None:
                command.status = DeviceCommand.Status.DELIVERED
                command.delivered_at = now
                command.save(update_fields=["status", "delivered_at"])
                record_audit(
                    action=AuditLog.Action.COMMAND_CLAIM,
                    actor_type=AuditLog.ActorType.DEVICE,
                    actor_label=device.device_id,
                    source_device_id=device.device_id,
                    source_channel=AuditLog.SourceChannel.DEVICE_API,
                    request=request,
                    target_type=AuditLog.TargetType.COMMAND,
                    target_id=command.pk,
                    target_label=f"Command #{command.pk}",
                    old_value={"status": DeviceCommand.Status.PENDING},
                    new_value={
                        "status": DeviceCommand.Status.DELIVERED,
                        "device_id": device.device_id,
                        "target_slot": command.target_slot,
                    },
                    reason=(
                        "Device claimed a queued "
                        f"{command.get_command_display().lower()} command."
                    ),
                )

        device.mark_seen()
        return Response(
            {
                "device_id": device.device_id,
                "server_time": now.isoformat(),
                "commands": (
                    [DeviceCommandDeliverySerializer(command).data]
                    if command is not None
                    else []
                ),
            }
        )


class DeviceCommandResultView(APIView):
    """POST /api/device/commands/result/ - report the outcome of a command."""

    authentication_classes = [DeviceAPIKeyAuthentication]
    permission_classes = [IsDeviceAuthenticated]

    def post(self, request):
        serializer = DeviceCommandResultSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        device = Device.objects.filter(device_id=data["device_id"]).first()
        if device is None:
            return Response(
                {"detail": "Unknown device_id. Register the device first."},
                status=status.HTTP_404_NOT_FOUND,
            )

        command = DeviceCommand.objects.filter(
            pk=data["command_id"], device=device
        ).first()
        if command is None:
            return Response(
                {"detail": "Unknown command for this device."},
                status=status.HTTP_404_NOT_FOUND,
            )

        now = timezone.now()
        if command.status in (
            DeviceCommand.Status.COMPLETED,
            DeviceCommand.Status.FAILED,
        ):
            device.mark_seen()
            return Response(
                {
                    "detail": "This command has already finished.",
                    "command": DeviceCommandSerializer(command).data,
                }
            )

        if command.status == DeviceCommand.Status.EXPIRED or (
            command.status in DeviceCommand.ACTIVE_STATUSES
            and command.expires_at <= now
        ):
            if command.status != DeviceCommand.Status.EXPIRED:
                _expire_command(command, now)
            else:
                _release_enroll_reservation(
                    command,
                    f"Reservation released because command #{command.pk} expired.",
                )
            device.mark_seen()
            return Response(
                {"detail": "This command has expired."},
                status=status.HTTP_409_CONFLICT,
            )

        if command.command == DeviceCommand.Command.DELETE_SLOT:
            slot_number = command.target_slot
            conflict_detail = ""
            if data["success"] and slot_number is not None:
                try:
                    delete_slot(
                        slot_number,
                        actor=command.requested_by,
                        device=device,
                        command=command,
                        request=request,
                        reason=(
                            f"Remote deletion completed on {device.device_id} for "
                            f"slot {slot_number}."
                        ),
                    )
                except SlotConflict as exc:
                    conflict_detail = exc.message
                    command.status = DeviceCommand.Status.FAILED
                    command.hardware_slot = None
                    default_detail = exc.message
                else:
                    command.status = DeviceCommand.Status.COMPLETED
                    command.hardware_slot = slot_number
                    default_detail = (
                        f"Fingerprint removed from sensor slot {slot_number}."
                    )
            elif data["success"]:
                command.status = DeviceCommand.Status.FAILED
                command.hardware_slot = None
                default_detail = "Deletion command had no target slot."
            else:
                command.status = DeviceCommand.Status.FAILED
                command.hardware_slot = None
                default_detail = "Slot deletion did not complete on the device."

            command.detail = data.get("detail", "").strip() or default_detail
            command.completed_at = now
            command.save(
                update_fields=[
                    "status",
                    "hardware_slot",
                    "detail",
                    "completed_at",
                ]
            )
            record_audit(
                action=(
                    AuditLog.Action.SLOT_CONFLICT
                    if conflict_detail
                    else AuditLog.Action.COMMAND_RESULT
                ),
                outcome=(
                    AuditLog.Outcome.DENIED
                    if conflict_detail
                    else AuditLog.Outcome.SUCCESS
                    if data["success"]
                    else AuditLog.Outcome.FAILURE
                ),
                actor_type=AuditLog.ActorType.DEVICE,
                actor_label=device.device_id,
                source_device_id=device.device_id,
                source_channel=AuditLog.SourceChannel.DEVICE_API,
                request=request,
                target_type=(
                    AuditLog.TargetType.FINGERPRINT_SLOT
                    if conflict_detail
                    else AuditLog.TargetType.COMMAND
                ),
                target_id=(
                    slot_number if conflict_detail else command.pk
                ),
                target_label=(
                    f"Slot {slot_number}" if conflict_detail else f"Command #{command.pk}"
                ),
                old_value=(
                    {"slot_number": slot_number, "status": "DELETE_QUEUED"}
                    if slot_number is not None
                    else None
                ),
                new_value={
                    "status": command.status,
                    "slot_number": slot_number,
                    "hardware_slot": command.hardware_slot,
                    "member_id": command.member_id,
                    "device_id": device.device_id,
                },
                reason=command.detail,
            )
            device.mark_seen()
            return Response(
                {
                    "detail": command.detail,
                    "command": DeviceCommandSerializer(command).data,
                },
                status=(
                    status.HTTP_409_CONFLICT
                    if conflict_detail
                    else status.HTTP_200_OK
                ),
            )

        if data["success"]:
            reported_slot = data.get("hardware_slot")
            try:
                occupy_slot(
                    reported_slot,
                    member=command.member,
                    device=device,
                    source=FingerprintSlot.Source.REMOTE_DASHBOARD,
                    command=command,
                    request=request,
                )
            except SlotConflict as exc:
                command.status = DeviceCommand.Status.FAILED
                command.hardware_slot = None
                command.detail = exc.message
                command.completed_at = now
                command.save(
                    update_fields=[
                        "status",
                        "hardware_slot",
                        "detail",
                        "completed_at",
                    ]
                )
                if command.target_slot:
                    release_slot(
                        command.target_slot,
                        command=command,
                        reason=f"Reservation released after conflict: {exc.message}",
                    )
                record_audit(
                    action=AuditLog.Action.SLOT_CONFLICT,
                    outcome=AuditLog.Outcome.DENIED,
                    actor_type=AuditLog.ActorType.DEVICE,
                    actor_label=device.device_id,
                    source_device_id=device.device_id,
                    source_channel=AuditLog.SourceChannel.DEVICE_API,
                    request=request,
                    target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                    target_id=reported_slot,
                    target_label=f"Slot {reported_slot}",
                    reason=exc.message,
                )
                device.mark_seen()
                return Response(
                    {"detail": exc.message, "command": DeviceCommandSerializer(command).data},
                    status=status.HTTP_409_CONFLICT,
                )

            command.status = DeviceCommand.Status.COMPLETED
            command.hardware_slot = reported_slot
            default_detail = (
                f"Fingerprint stored in sensor slot {command.hardware_slot}."
            )
            if command.target_slot and command.target_slot != reported_slot:
                release_slot(
                    command.target_slot,
                    command=command,
                    reason=(
                        f"Reserved slot {command.target_slot} released; the device "
                        f"stored the fingerprint in slot {reported_slot}."
                    ),
                )
        else:
            command.status = DeviceCommand.Status.FAILED
            command.hardware_slot = None
            default_detail = "Enrollment did not complete on the device."
            if command.target_slot:
                release_slot(
                    command.target_slot,
                    command=command,
                    reason=f"Reservation released because command #{command.pk} failed.",
                )

        command.detail = data.get("detail", "").strip() or default_detail
        command.completed_at = now
        command.save(
            update_fields=[
                "status",
                "hardware_slot",
                "detail",
                "completed_at",
            ]
        )
        record_audit(
            action=(
                AuditLog.Action.ENROLL_SUCCESS
                if data["success"]
                else AuditLog.Action.ENROLL_FAIL
            ),
            outcome=(
                AuditLog.Outcome.SUCCESS if data["success"] else AuditLog.Outcome.FAILURE
            ),
            actor_type=AuditLog.ActorType.DEVICE,
            actor_label=device.device_id,
            source_device_id=device.device_id,
            source_channel=AuditLog.SourceChannel.DEVICE_API,
            request=request,
            target_type=AuditLog.TargetType.COMMAND,
            target_id=command.pk,
            target_label=f"Command #{command.pk}",
            new_value={
                "status": command.status,
                "hardware_slot": command.hardware_slot,
                "target_slot": command.target_slot,
                "member_id": command.member_id,
            },
            reason=command.detail,
        )
        device.mark_seen()
        return Response(
            {
                "detail": command.detail,
                "command": DeviceCommandSerializer(command).data,
            }
        )


class DeviceViewSet(viewsets.ReadOnlyModelViewSet):
    """GET /api/devices/ - dashboard list of installed devices."""

    permission_classes = [IsAuthenticated]
    serializer_class = DeviceSerializer
    queryset = Device.objects.prefetch_related("commands").all()

    def get_queryset(self):
        queryset = super().get_queryset()
        search = self.request.query_params.get("search", "").strip()
        if search:
            queryset = queryset.filter(
                Q(location_name__icontains=search) | Q(device_id__icontains=search)
            )
        return queryset

    @action(
        detail=True,
        methods=["post"],
        url_path="enroll",
        permission_classes=[IsAuthenticated, IsAdministrator],
    )
    def enroll(self, request, pk=None):
        """Queue remote fingerprint enrollment for one terminal (admin only)."""
        device = self.get_object()

        member = None
        raw_member_id = request.data.get("member_id")
        if raw_member_id not in (None, "", 0, "0"):
            try:
                member_id = int(raw_member_id)
            except (TypeError, ValueError):
                return Response(
                    {"detail": "member_id must be a valid person id."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            member = Member.objects.filter(pk=member_id, is_active=True).first()
            if member is None:
                return Response(
                    {"detail": "No active person has that member_id."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        if member is not None and member.hardware_slot:
            detail = (
                f"{member.full_name} already has a fingerprint enrolled in slot "
                f"{member.hardware_slot}. A person can only own one fingerprint slot."
            )
            record_audit(
                action=AuditLog.Action.SLOT_CONFLICT,
                outcome=AuditLog.Outcome.DENIED,
                actor=request.user,
                request=request,
                target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                target_id=member.hardware_slot,
                target_label=f"Slot {member.hardware_slot}",
                old_value={"slot_number": member.hardware_slot, "owner": member.full_name},
                new_value={"requested_for": member.full_name, "device_id": device.device_id},
                reason=detail,
            )
            return Response(
                {
                    "detail": detail,
                    "errors": {"hardware_slot": [detail]},
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        raw_target = (
            request.data.get("slot_number")
            if request.data.get("slot_number") not in (None, "")
            else request.data.get("hardware_slot")
            if request.data.get("hardware_slot") not in (None, "")
            else request.data.get("target_slot")
        )
        target_slot = None
        if raw_target not in (None, ""):
            try:
                target_slot = int(raw_target)
            except (TypeError, ValueError):
                return Response(
                    {"detail": "Slot number must be a whole number between 1 and 127."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not 1 <= target_slot <= MAX_FINGERPRINT_SLOTS:
                return Response(
                    {"detail": "Slot number must be between 1 and 127."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            owner, _owner_member, _row, slot_status = get_slot_owner(target_slot)
            if owner:
                detail = (
                    f"Slot {target_slot} is reserved for an active enrollment command. "
                    "Choose another free slot or wait for it to finish."
                    if slot_status == FingerprintSlot.Status.RESERVED
                    else f"Slot {target_slot} is already taken by {owner}. Choose "
                    "another free slot or clear that person's slot first."
                )
                record_audit(
                    action=AuditLog.Action.SLOT_CONFLICT,
                    outcome=AuditLog.Outcome.DENIED,
                    actor=request.user,
                    request=request,
                    target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                    target_id=target_slot,
                    target_label=f"Slot {target_slot}",
                    old_value={"slot_number": target_slot, "owner": owner},
                    new_value={"requested_for": member.full_name if member else "", "device_id": device.device_id},
                    reason=detail,
                )
                return Response(
                    {
                        "detail": detail,
                        "errors": {"hardware_slot": [detail]},
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        now = timezone.now()
        expires_at = now + timedelta(seconds=settings.DEVICE_COMMAND_TTL_SECONDS)

        try:
            with transaction.atomic():
                device = Device.objects.select_for_update().get(pk=device.pk)
                stale = list(
                    DeviceCommand.objects.filter(
                        device=device,
                        status__in=DeviceCommand.ACTIVE_STATUSES,
                        expires_at__lte=now,
                    )
                )
                for stale_command in stale:
                    _expire_command(stale_command, now)

                active = (
                    DeviceCommand.objects.filter(
                        device=device,
                        status__in=DeviceCommand.ACTIVE_STATUSES,
                        expires_at__gt=now,
                    )
                    .order_by("-created_at")
                    .first()
                )
                if active is not None:
                    if active.command != DeviceCommand.Command.ENROLL:
                        return Response(
                            {
                                "detail": (
                                    "This device is already running a slot deletion "
                                    "command. Wait for it to finish before enrolling "
                                    "a fingerprint."
                                ),
                                "command": DeviceCommandSerializer(active).data,
                            },
                            status=status.HTTP_409_CONFLICT,
                        )
                    if active.status == DeviceCommand.Status.DELIVERED:
                        detail = "This device is already running an enrollment command."
                    else:
                        detail = "An enrollment command is already queued for this device."
                    return Response(
                        {
                            "detail": detail,
                            "command": DeviceCommandSerializer(active).data,
                        },
                        status=status.HTTP_200_OK,
                    )

                command = DeviceCommand.objects.create(
                    device=device,
                    command=DeviceCommand.Command.ENROLL,
                    status=DeviceCommand.Status.PENDING,
                    requested_by=request.user,
                    member=member,
                    target_slot=target_slot,
                    expires_at=expires_at,
                )
                if target_slot is not None:
                    reserve_slot(
                        target_slot,
                        command,
                        actor=request.user,
                        request=request,
                    )
                else:
                    record_audit(
                        action=AuditLog.Action.ENROLL_QUEUE,
                        actor=request.user,
                        request=request,
                        target_type=AuditLog.TargetType.COMMAND,
                        target_id=command.pk,
                        target_label=f"Command #{command.pk}",
                        new_value={
                            "device_id": device.device_id,
                            "member_id": member.pk if member else None,
                            "member_name": member.full_name if member else "",
                            "status": DeviceCommand.Status.PENDING,
                        },
                        reason="Remote fingerprint enrollment queued (automatic free slot).",
                    )
        except SlotConflict as exc:
            record_audit(
                action=AuditLog.Action.SLOT_CONFLICT,
                outcome=AuditLog.Outcome.DENIED,
                actor=request.user,
                request=request,
                target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                target_id=target_slot,
                target_label=f"Slot {target_slot}",
                reason=exc.message,
            )
            return Response(
                {"detail": exc.message, "errors": {"hardware_slot": [exc.message]}},
                status=status.HTTP_400_BAD_REQUEST,
            )

        ttl_minutes = max(1, round(settings.DEVICE_COMMAND_TTL_SECONDS / 60))
        detail = (
            "Remote enrollment armed. The device will start on its next poll - "
            "place the finger on the sensor twice."
        )
        if target_slot is not None:
            detail += f" Target sensor slot: {target_slot}."
        if member is not None:
            detail += f" Slot will be assigned to {member.full_name}."
        if not is_device_online(device, now):
            detail += (
                f" The device is currently offline; this command expires in "
                f"{ttl_minutes} minute(s)."
            )
        return Response(
            {
                "detail": detail,
                "command": DeviceCommandSerializer(command).data,
            },
            status=status.HTTP_201_CREATED,
        )
