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
from logs.models import EntryLog
from logs.serializers import EntryLogSerializer
from logs.services import record_entry
from members.crypto import InvalidToken, decrypt_template
from members.models import FingerprintTemplate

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


class DeviceEventView(APIView):
    """POST /api/device/event/ - device reports a local match result."""

    authentication_classes = [DeviceAPIKeyAuthentication]
    permission_classes = [IsDeviceAuthenticated]

    def post(self, request):
        serializer = DeviceEventSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        log = record_entry(
            device=data["device"],
            status=data["status"],
            member=data["member"],
            hardware_slot=data.get("hardware_slot"),
            timestamp=data["timestamp"],
            synced_from_device=data["synced_from_device"],
        )

        # Hardware enrollment is an informational system event, not an access
        # attempt, so it returns 200 OK instead of 201 Created.
        response_status = (
            status.HTTP_200_OK
            if data["status"] == EntryLog.Status.ENROLLED
            else status.HTTP_201_CREATED
        )
        return Response(EntryLogSerializer(log).data, status=response_status)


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

            DeviceCommand.objects.filter(
                device=device,
                status=DeviceCommand.Status.PENDING,
                expires_at__lte=now,
            ).update(status=DeviceCommand.Status.EXPIRED, completed_at=now)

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
            command.status == DeviceCommand.Status.PENDING
            and command.expires_at <= now
        ):
            return Response(
                {"detail": "This enrollment command has expired."},
                status=status.HTTP_409_CONFLICT,
            )

        if data["success"]:
            command.status = DeviceCommand.Status.COMPLETED
            command.hardware_slot = data.get("hardware_slot")
            default_detail = (
                f"Fingerprint stored in sensor slot {command.hardware_slot}."
            )
        else:
            command.status = DeviceCommand.Status.FAILED
            command.hardware_slot = None
            default_detail = "Enrollment did not complete on the device."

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
        now = timezone.now()
        expires_at = now + timedelta(seconds=settings.DEVICE_COMMAND_TTL_SECONDS)

        with transaction.atomic():
            device = Device.objects.select_for_update().get(pk=device.pk)
            DeviceCommand.objects.filter(
                device=device,
                status__in=DeviceCommand.ACTIVE_STATUSES,
                expires_at__lte=now,
            ).update(status=DeviceCommand.Status.EXPIRED, completed_at=now)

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
                expires_at=expires_at,
            )

        ttl_minutes = max(1, round(settings.DEVICE_COMMAND_TTL_SECONDS / 60))
        detail = (
            "Remote enrollment armed. The device will start on its next poll - "
            "place the finger on the sensor twice."
        )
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
