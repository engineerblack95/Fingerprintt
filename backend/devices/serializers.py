from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers

from logs.models import EntryLog
from members.models import Member

from .models import Device, DeviceCommand
from .utils import is_device_online


class DeviceCommandSerializer(serializers.ModelSerializer):
    status = serializers.SerializerMethodField()
    status_display = serializers.SerializerMethodField()
    command_display = serializers.SerializerMethodField()
    member_id = serializers.IntegerField(read_only=True)
    member_name = serializers.SerializerMethodField()

    class Meta:
        model = DeviceCommand
        fields = (
            "id",
            "command",
            "command_display",
            "status",
            "status_display",
            "hardware_slot",
            "target_slot",
            "member_id",
            "member_name",
            "detail",
            "created_at",
            "delivered_at",
            "completed_at",
            "expires_at",
        )
        read_only_fields = fields

    def get_status(self, obj: DeviceCommand) -> str:
        return obj.effective_status()

    def get_status_display(self, obj: DeviceCommand) -> str:
        return dict(DeviceCommand.Status.choices).get(
            obj.effective_status(), obj.effective_status()
        )

    def get_command_display(self, obj: DeviceCommand) -> str:
        return obj.get_command_display()

    def get_member_name(self, obj: DeviceCommand) -> str:
        return obj.member.full_name if obj.member_id else ""


class DeviceSerializer(serializers.ModelSerializer):
    is_online = serializers.SerializerMethodField()
    remote_enrollment = serializers.SerializerMethodField()

    class Meta:
        model = Device
        fields = (
            "id",
            "device_id",
            "location_name",
            "is_online",
            "last_seen_at",
            "remote_enrollment",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields

    def get_is_online(self, obj: Device) -> bool:
        return is_device_online(obj)

    def get_remote_enrollment(self, obj: Device):
        prefetched = getattr(obj, "_prefetched_objects_cache", {}).get("commands")
        latest = prefetched[0] if prefetched else (
            None if prefetched is not None else obj.commands.first()
        )
        if latest is None:
            return None
        return DeviceCommandSerializer(latest, context=self.context).data


class DeviceCommandPollSerializer(serializers.Serializer):
    device_id = serializers.CharField(max_length=100)


class DeviceCommandDeliverySerializer(serializers.ModelSerializer):
    class Meta:
        model = DeviceCommand
        fields = ("id", "command", "target_slot", "created_at", "expires_at")
        read_only_fields = fields


class DeviceCommandResultSerializer(serializers.Serializer):
    device_id = serializers.CharField(max_length=100)
    command_id = serializers.IntegerField(min_value=1)
    success = serializers.BooleanField()
    hardware_slot = serializers.IntegerField(
        min_value=1, max_value=127, required=False, allow_null=True
    )
    detail = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default=""
    )

    def validate(self, attrs):
        if attrs["success"] and attrs.get("hardware_slot") is None:
            raise serializers.ValidationError(
                {"hardware_slot": "hardware_slot (1-127) is required when success is true."}
            )
        if not attrs["success"]:
            attrs["hardware_slot"] = None
        return attrs


class DeviceEventSerializer(serializers.Serializer):
    """Validates the result payload posted by the edge device.

    The device performs matching locally. It only ever sends the *result* -
    never a fingerprint image or template.
    """

    device_id = serializers.CharField(max_length=100)
    status = serializers.ChoiceField(choices=EntryLog.Status.choices)
    member_id = serializers.IntegerField(required=False, allow_null=True)
    hardware_slot = serializers.IntegerField(
        required=False, allow_null=True, min_value=1, max_value=127
    )
    timestamp = serializers.DateTimeField(required=False, allow_null=True)
    synced_from_device = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        now = timezone.now()
        status = attrs["status"]
        member_id = attrs.get("member_id")
        hardware_slot = attrs.get("hardware_slot")

        if status == EntryLog.Status.UNKNOWN:
            # Older firmware omitted member_id; newer firmware sends 0.
            if member_id not in (None, 0):
                raise serializers.ValidationError(
                    {"member_id": "member_id must be null or 0 when status is UNKNOWN."}
                )
            member = None
        elif status == EntryLog.Status.ENROLLED:
            # Hardware enrollment reports the AS608 sensor slot (1-127), not a
            # Django Member primary key. It never links to a Member row.
            slot = hardware_slot if hardware_slot is not None else member_id
            if slot is None:
                raise serializers.ValidationError(
                    {"hardware_slot": "hardware_slot (1-127) is required for ENROLLED events."}
                )
            if not 1 <= slot <= 127:
                raise serializers.ValidationError(
                    {"hardware_slot": "hardware_slot must be an AS608 slot between 1 and 127."}
                )
            member = None
            hardware_slot = slot
            member_id = None
        else:
            # The firmware only knows the matched AS608 slot. Prefer the
            # explicit slot assignment; older API clients send the Django Member
            # pk directly, and older installations kept slot == Member pk.
            member = (
                Member.objects.filter(hardware_slot=hardware_slot).first()
                if hardware_slot is not None
                else None
            )
            if member is None and member_id not in (None, 0):
                member = Member.objects.filter(pk=member_id).first()
            if member is None and hardware_slot is not None:
                # Legacy installations kept slot == Member pk. Only honour
                # that fallback when the candidate is not mapped to another
                # slot and still has template data; otherwise a stale sensor
                # template left after slot deletion could unlock an unrelated
                # member whose primary key happens to match the slot number.
                candidate = Member.objects.filter(pk=hardware_slot).first()
                if candidate is not None and candidate.hardware_slot == hardware_slot:
                    member = candidate
                elif (
                    candidate is not None
                    and candidate.hardware_slot is None
                    and candidate.fingerprints.exists()
                ):
                    member = candidate

            if member is None:
                # A local sensor match without a dashboard person is an
                # unregistered finger, not a Member/Visitor access event.
                status = EntryLog.Status.UNKNOWN
                attrs["status"] = status
                member_id = None
            else:
                if not member.is_active:
                    raise serializers.ValidationError(
                        {"member_id": "This member is deactivated and cannot enter."}
                    )
                if hardware_slot is None:
                    hardware_slot = member.hardware_slot
                if hardware_slot is not None:
                    # The device sends a generic MEMBER result after a local
                    # match. Resolve the actual role from the assigned person.
                    status = member.role
                    attrs["status"] = status
                elif member.role != status:
                    raise serializers.ValidationError(
                        {
                            "status": (
                                f"Member #{member.id} is registered as {member.role}; "
                                f"the event status must be {member.role}."
                            )
                        }
                    )

        device = Device.objects.filter(device_id=attrs["device_id"]).first()
        if device is None:
            raise serializers.ValidationError(
                {
                    "device_id": (
                        "Unknown device_id. Register the device in the admin "
                        "before sending events."
                    )
                }
            )

        timestamp = attrs.get("timestamp") or now
        if timestamp > now + timedelta(minutes=5):
            raise serializers.ValidationError(
                {"timestamp": "Event timestamp cannot be more than 5 minutes in the future."}
            )

        # Anything older than two minutes is treated as a buffered event that
        # the device is replaying after a network outage.
        buffered = (now - timestamp) > timedelta(minutes=2)
        attrs["synced_from_device"] = bool(
            attrs.get("synced_from_device") or buffered
        )
        attrs["timestamp"] = timestamp
        attrs["member"] = member
        attrs["hardware_slot"] = hardware_slot
        attrs["device"] = device
        return attrs


class HeartbeatSerializer(serializers.Serializer):
    device_id = serializers.CharField(max_length=100)


class TemplateSyncQuerySerializer(serializers.Serializer):
    device_id = serializers.CharField(max_length=100)
    since = serializers.DateTimeField(required=False, allow_null=True)
