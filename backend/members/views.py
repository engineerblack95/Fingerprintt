from django.db import transaction
from django.db.models import Q
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsAdminOrReadOnly
from audit.models import AuditLog
from audit.services import record_audit

from .models import FingerprintSlot, FingerprintTemplate, Member
from .serializers import (
    EnrollSerializer,
    MemberSerializer,
    MemberWriteSerializer,
)
from .slots import (
    MAX_FINGERPRINT_SLOTS,
    SlotConflict,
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
                    "member_name": member.full_name if member else "",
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
