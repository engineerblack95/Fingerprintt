import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

from .serializers import AuditLogSerializer

logger = logging.getLogger(__name__)

AUDIT_GROUP = "audit"


def build_audit_payload(audit_log) -> dict:
    """The exact event shape consumed by the administrator audit page."""
    return {
        "type": "audit_event",
        "payload": AuditLogSerializer(audit_log).data,
    }


def broadcast_audit(audit_log) -> None:
    channel_layer = get_channel_layer()
    if channel_layer is None:
        logger.warning("No channel layer configured; audit event was not broadcast.")
        return
    try:
        async_to_sync(channel_layer.group_send)(
            AUDIT_GROUP,
            build_audit_payload(audit_log),
        )
    except Exception:  # pragma: no cover - side-effect guard
        logger.exception("Failed to broadcast audit event %s", audit_log.pk)
