from rest_framework import serializers

from .models import AuditLog


class AuditLogSerializer(serializers.ModelSerializer):
    action_display = serializers.CharField(source="get_action_display", read_only=True)
    outcome_display = serializers.CharField(source="get_outcome_display", read_only=True)
    actor_type_display = serializers.CharField(source="get_actor_type_display", read_only=True)
    target_type_display = serializers.CharField(source="get_target_type_display", read_only=True)
    source_channel_display = serializers.CharField(
        source="get_source_channel_display", read_only=True
    )

    class Meta:
        model = AuditLog
        fields = (
            "id",
            "timestamp",
            "actor_type",
            "actor_type_display",
            "actor_user",
            "actor_label",
            "action",
            "action_display",
            "target_type",
            "target_type_display",
            "target_id",
            "target_label",
            "outcome",
            "outcome_display",
            "source_ip",
            "source_device_id",
            "source_channel",
            "source_channel_display",
            "old_value",
            "new_value",
            "reason",
            "metadata",
        )
        read_only_fields = fields
