from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsAdminOrReadOnly, IsAdministrator
from audit.models import AuditLog
from audit.services import record_audit
from devices.models import Device, DeviceCommand
from devices.serializers import DeviceCommandSerializer
from devices.utils import is_device_online
from logs.models import EntryLog

from .models import FingerprintSlot, FingerprintTemplate, Member
from .serializers import (
    EnrollSerializer,
    MemberSerializer,
    MemberWriteSerializer,
)
from .slots import (
    MAX_FINGERPRINT_SLOTS,
    SlotConflict,
    delete_slot,
    release_slot,
    sync_member_slot,
)


def _member_snapshot(member: Member) -> dict:
    return {
        "id": member.pk,
        "username": member.username,
        "full_name": member.full_name,
        "phone_number": member.phone_number,
        "email": member.email,
        "role": member.role,
        "hardware_slot": member.hardware_slot,
        "is_active": member.is_active,
    }


class MemberViewSet(viewsets.ModelViewSet):
    """Owner-facing CRUD for registered members and visitors."""

    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    queryset = Member.objects.prefetch_related("fingerprints").all()

    def get_serializer_class(self):
        if self.action in {"create", "update", "partial_update"}:
            return MemberWriteSerializer
        return MemberSerializer

    def get_queryset(self):
        queryset = super().get_queryset()
        params = self.request.query_params

        role = params.get("role")
        if role:
            queryset = queryset.filter(role=role.upper())

        is_active = params.get("is_active")
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active.lower() in {"1", "true", "yes"})

        search = params.get("search", "").strip()
        if search:
            queryset = queryset.filter(
                Q(full_name__icontains=search)
                | Q(username__icontains=search)
                | Q(email__icontains=search)
                | Q(phone_number__icontains=search)
            )
        return queryset

    def create(self, request, *args, **kwargs):
        write = self.get_serializer(data=request.data)
        write.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                member = write.save()
                sync_member_slot(
                    member,
                    source=FingerprintSlot.Source.MANUAL_ASSIGNMENT,
                    actor=request.user,
                    request=request,
                )
        except SlotConflict as exc:
            record_audit(
                action=AuditLog.Action.SLOT_CONFLICT,
                outcome=AuditLog.Outcome.DENIED,
                request=request,
                target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                target_id=write.validated_data.get("hardware_slot"),
                target_label=f"Slot {write.validated_data.get('hardware_slot')}",
                reason=exc.message,
            )
            return Response(
                {
                    "detail": exc.message,
                    "errors": {"hardware_slot": [exc.message]},
                    "status_code": status.HTTP_400_BAD_REQUEST,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        record_audit(
            action=AuditLog.Action.CREATE,
            request=request,
            target_type=AuditLog.TargetType.MEMBER,
            target_id=member.pk,
            target_label=member.full_name,
            new_value=_member_snapshot(member),
            reason="Registered a new person.",
        )
        read = MemberSerializer(member, context={"request": request})
        return Response(read.data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        before = _member_snapshot(instance)
        previous_slot = instance.hardware_slot
        write = self.get_serializer(instance, data=request.data, partial=partial)
        write.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                member = write.save()
                sync_member_slot(
                    member,
                    previous_slot=previous_slot,
                    source=FingerprintSlot.Source.MANUAL_ASSIGNMENT,
                    actor=request.user,
                    request=request,
                )
        except SlotConflict as exc:
            record_audit(
                action=AuditLog.Action.SLOT_CONFLICT,
                outcome=AuditLog.Outcome.DENIED,
                request=request,
                target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                target_id=write.validated_data.get("hardware_slot"),
                target_label=f"Slot {write.validated_data.get('hardware_slot')}",
                reason=exc.message,
            )
            return Response(
                {
                    "detail": exc.message,
                    "errors": {"hardware_slot": [exc.message]},
                    "status_code": status.HTTP_400_BAD_REQUEST,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        record_audit(
            action=AuditLog.Action.UPDATE,
            request=request,
            target_type=AuditLog.TargetType.MEMBER,
            target_id=member.pk,
            target_label=member.full_name,
            old_value=before,
            new_value=_member_snapshot(member),
            reason="Updated person profile.",
        )
        read = MemberSerializer(member, context={"request": request})
        return Response(read.data)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        snapshot = _member_snapshot(instance)
        slot = instance.hardware_slot
        with transaction.atomic():
            if slot:
                release_slot(
                    slot,
                    member=instance,
                    reason=f"Slot {slot} freed because {instance.full_name} was deleted.",
                    actor=request.user,
                    request=request,
                )
            instance.delete()
        record_audit(
            action=AuditLog.Action.DELETE,
            request=request,
            target_type=AuditLog.TargetType.MEMBER,
            target_id=snapshot["id"],
            target_label=snapshot["full_name"],
            old_value=snapshot,
            reason="Deleted person profile.",
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], url_path="enroll")
    def enroll(self, request, pk=None):
        """Queue (or upload) a fingerprint template for the next device sync."""
        member = self.get_object()
        serializer = EnrollSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        template, created = serializer.save_for_member(member)

        detail = (
            "New fingerprint template stored and queued for device sync."
            if created
            else "Existing fingerprint templates queued for device sync."
        )
        record_audit(
            action=AuditLog.Action.ENROLL_QUEUE,
            request=request,
            target_type=AuditLog.TargetType.MEMBER,
            target_id=member.pk,
            target_label=member.full_name,
            new_value={"template_id": template.id if template else None},
            reason=detail,
        )
        return Response(
            {
                "detail": detail,
                "template_id": template.id if template else None,
                "member": MemberSerializer(member, context={"request": request}).data,
            }
        )

    @action(detail=True, methods=["get"], url_path="fingerprints")
    def fingerprints(self, request, pk=None):
        """Status of the member's templates (never returns template bytes)."""
        member = self.get_object()
        templates = member.fingerprints.all()
        return Response(
            {
                "count": templates.count(),
                "pending": templates.filter(
                    sync_status=FingerprintTemplate.SyncStatus.PENDING
                ).count(),
                "synced": templates.filter(
                    sync_status=FingerprintTemplate.SyncStatus.SYNCED
                ).count(),
            }
        )


class FingerprintSlotListView(APIView):
    """GET /api/fingerprint-slots/ - full 1-127 slot map with owner labels."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        rows = {
            row.slot_number: row
            for row in FingerprintSlot.objects.select_related("member", "device").all()
        }
        members_by_slot = {
            m.hardware_slot: m
            for m in Member.objects.exclude(hardware_slot__isnull=True)
        }
        slots = []
        for number in range(1, MAX_FINGERPRINT_SLOTS + 1):
            row = rows.get(number)
            member = members_by_slot.get(number) or (row.member if row else None)
            if row is not None:
                status_value = row.status
                source = row.source
            elif member is not None:
                status_value = FingerprintSlot.Status.OCCUPIED
                source = FingerprintSlot.Source.MANUAL_ASSIGNMENT
            else:
                status_value = "FREE"
                source = ""
            slots.append(
                {
                    "slot_number": number,
                    "status": status_value,
                    "member_id": member.pk if member else None,
                    "member_name": (member.full_name or member.username) if member else "",
                    "device_id": (
                        row.device.device_id
                        if row is not None and row.device_id and row.device is not None
                        else ""
                    ),
                    "source": source,
                    "enrolled_at": row.enrolled_at.isoformat()
                    if row and row.enrolled_at
                    else None,
                }
            )
        occupied = sum(1 for s in slots if s["status"] == "OCCUPIED")
        reserved = sum(1 for s in slots if s["status"] == "RESERVED")
        return Response(
            {
                "total": MAX_FINGERPRINT_SLOTS,
                "occupied": occupied,
                "reserved": reserved,
                "available": MAX_FINGERPRINT_SLOTS - occupied - reserved,
                "slots": slots,
            }
        )


class FingerprintSlotDeleteView(APIView):
    """POST /api/fingerprint-slots/<slot>/delete/ - queue physical sensor erase."""

    permission_classes = [IsAuthenticated, IsAdministrator]

    def post(self, request, slot_number):
        slot_number = int(slot_number)
        if not 1 <= slot_number <= MAX_FINGERPRINT_SLOTS:
            return Response(
                {"detail": "Slot number must be between 1 and 127."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        now = timezone.now()
        with transaction.atomic():
            row = (
                FingerprintSlot.objects.select_for_update()
                .filter(slot_number=slot_number)
                .first()
            )
            member = (
                Member.objects.select_for_update()
                .filter(hardware_slot=slot_number)
                .first()
            )
            if row is not None and row.status == FingerprintSlot.Status.RESERVED:
                detail = (
                    f"Slot {slot_number} is reserved for an active enrollment "
                    "command. Wait for it to finish before deleting it."
                )
                record_audit(
                    action=AuditLog.Action.SLOT_CONFLICT,
                    outcome=AuditLog.Outcome.DENIED,
                    actor=request.user,
                    request=request,
                    target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                    target_id=slot_number,
                    target_label=f"Slot {slot_number}",
                    old_value={"slot_number": slot_number, "status": row.status},
                    new_value={"requested_action": "delete"},
                    reason=detail,
                )
                return Response(
                    {"detail": detail},
                    status=status.HTTP_409_CONFLICT,
                )
            # Deleting removes the slot from the database immediately while the
            # physical erase command is still pending/completing. Repeated
            # requests during that window should return the same command
            # instead of "already free".
            active_delete = (
                DeviceCommand.objects.select_related("device")
                .filter(
                    command=DeviceCommand.Command.DELETE_SLOT,
                    target_slot=slot_number,
                    status__in=DeviceCommand.ACTIVE_STATUSES,
                    expires_at__gt=now,
                )
                .order_by("-created_at")
                .first()
            )
            if active_delete is not None:
                return Response(
                    {
                        "detail": (
                            f"Slot {slot_number} was already deleted from the system. "
                            f"Sensor erase is still pending on {active_delete.device.device_id}."
                        ),
                        "command": DeviceCommandSerializer(active_delete).data,
                        "device_id": active_delete.device.device_id,
                        "device_online": is_device_online(active_delete.device, now),
                        "slot_deleted": True,
                        "slot_number": slot_number,
                    },
                    status=status.HTTP_200_OK,
                )
            if (row is None or row.status != FingerprintSlot.Status.OCCUPIED) and member is None:
                return Response(
                    {"detail": f"Slot {slot_number} is already free."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Pick the terminal that holds this slot's physical template. The
            # registry row normally records it; manual/legacy slots fall back to
            # an explicit device_id, the single installed device, or the latest
            # enrollment log for this slot.
            requested_device_id = str(request.data.get("device_id") or "").strip()
            device = None
            if row is not None and row.device_id and row.device is not None:
                device = row.device
            elif requested_device_id:
                device = Device.objects.filter(device_id=requested_device_id).first()
                # Older dashboard builds sent the numeric Device primary key in
                # device_id; accept it as a compatibility fallback.
                if device is None and requested_device_id.isdigit():
                    device = Device.objects.filter(pk=int(requested_device_id)).first()
                if device is None:
                    return Response(
                        {"detail": f"Unknown device_id: {requested_device_id}."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            else:
                devices = list(Device.objects.all()[:2])
                if len(devices) == 1:
                    device = devices[0]
                elif len(devices) > 1:
                    enrollment_log = (
                        EntryLog.objects.filter(
                            status=EntryLog.Status.ENROLLED,
                            hardware_slot=slot_number,
                        )
                        .select_related("device")
                        .order_by("-timestamp")
                        .first()
                    )
                    if enrollment_log is not None:
                        device = enrollment_log.device
                if device is None:
                    if not devices:
                        detail = "No fingerprint device is registered."
                    else:
                        detail = (
                            "Multiple devices are registered. Specify device_id to "
                            f"choose which terminal holds slot {slot_number}."
                        )
                    return Response(
                        {"detail": detail},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            device = Device.objects.select_for_update().get(pk=device.pk)

            # Expire overdue commands first and only release reservations that
            # belong to an enrollment reservation, never an occupied slot.
            stale_commands = list(
                DeviceCommand.objects.filter(
                    device=device,
                    status__in=DeviceCommand.ACTIVE_STATUSES,
                    expires_at__lte=now,
                )
            )
            for stale in stale_commands:
                stale.status = DeviceCommand.Status.EXPIRED
                stale.completed_at = now
                stale.save(update_fields=["status", "completed_at"])
                if stale.command == DeviceCommand.Command.ENROLL and stale.target_slot:
                    release_slot(
                        stale.target_slot,
                        command=stale,
                        reason=f"Reservation released because command #{stale.pk} expired.",
                    )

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
                detail = (
                    f"This device is already running a "
                    f"{active.get_command_display().lower()} command. Wait for "
                    "it to finish before deleting a slot."
                )
                record_audit(
                    action=AuditLog.Action.SLOT_CONFLICT,
                    outcome=AuditLog.Outcome.DENIED,
                    actor=request.user,
                    request=request,
                    target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                    target_id=slot_number,
                    target_label=f"Slot {slot_number}",
                    old_value={"slot_number": slot_number, "status": "OCCUPIED"},
                    new_value={
                        "requested_action": "delete",
                        "active_command_id": active.pk,
                    },
                    reason=detail,
                )
                return Response(
                    {
                        "detail": detail,
                        "command": DeviceCommandSerializer(active).data,
                    },
                    status=status.HTTP_409_CONFLICT,
                )

            owner_member = row.member if row is not None and row.member_id else member
            command = DeviceCommand.objects.create(
                device=device,
                command=DeviceCommand.Command.DELETE_SLOT,
                status=DeviceCommand.Status.PENDING,
                requested_by=request.user,
                member=owner_member,
                target_slot=slot_number,
                detail=f"Queued to remove sensor slot {slot_number}.",
                expires_at=now
                + timedelta(seconds=settings.DEVICE_COMMAND_TTL_SECONDS),
            )
            old_value = {
                "slot_number": slot_number,
                "status": FingerprintSlot.Status.OCCUPIED,
                "member_id": owner_member.pk if owner_member else None,
                "member_name": owner_member.full_name if owner_member else "",
                "device_id": device.device_id,
            }
            record_audit(
                action=AuditLog.Action.SLOT_DELETE_QUEUE,
                actor=request.user,
                request=request,
                target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                target_id=slot_number,
                target_label=f"Slot {slot_number}",
                old_value=old_value,
                new_value={
                    "slot_number": slot_number,
                    "status": "DELETE_QUEUED",
                    "command_id": command.pk,
                    "device_id": device.device_id,
                },
                reason=(
                    f"Remote deletion queued for slot {slot_number} "
                    f"({owner_member.full_name if owner_member else 'unassigned'})."
                ),
                metadata={"command_id": command.pk},
            )

            # Remove the slot from the dashboard, database, member profile and
            # encrypted template archive immediately. The queued DELETE_SLOT
            # command performs the physical AS608 erase on the terminal's next
            # poll (and confirms completion in DeviceCommandResultView).
            delete_slot(
                slot_number,
                actor=request.user,
                request=request,
                device=device,
                command=command,
                reason=(
                    f"Slot {slot_number} deleted from the system; sensor erase "
                    f"queued on {device.device_id}."
                ),
            )

        online = is_device_online(device, now)
        ttl_minutes = max(1, round(settings.DEVICE_COMMAND_TTL_SECONDS / 60))
        detail = (
            f"Slot {slot_number} was deleted from the system. The fingerprint "
            f"will be erased from {device.device_id} sensor memory on its next poll."
        )
        if not online:
            detail += (
                f" The device is currently offline; sensor cleanup expires in "
                f"{ttl_minutes} minute(s)."
            )
        return Response(
            {
                "detail": detail,
                "command": DeviceCommandSerializer(command).data,
                "device_id": device.device_id,
                "device_online": online,
                "slot_deleted": True,
                "slot_number": slot_number,
            },
            status=status.HTTP_201_CREATED,
        )


class SlotDeleteStatusView(APIView):
    """GET /api/fingerprint-slots/delete-commands/<pk>/ - live delete status."""

    permission_classes = [IsAuthenticated, IsAdministrator]

    def get(self, request, pk):
        command = (
            DeviceCommand.objects.select_related("device", "member")
            .filter(pk=pk, command=DeviceCommand.Command.DELETE_SLOT)
            .first()
        )
        if command is None:
            return Response(
                {"detail": "Unknown slot deletion command."},
                status=status.HTTP_404_NOT_FOUND,
            )
        now = timezone.now()
        if (
            command.status in DeviceCommand.ACTIVE_STATUSES
            and command.expires_at <= now
        ):
            command.status = DeviceCommand.Status.EXPIRED
            command.completed_at = now
            command.detail = (
                "Slot was deleted from the system, but sensor cleanup expired "
                "before the device confirmed the erase."
            )
            command.save(update_fields=["status", "completed_at", "detail"])
        return Response(
            {
                "slot_number": command.target_slot,
                "device_id": command.device.device_id,
                "command": DeviceCommandSerializer(command).data,
            }
        )
