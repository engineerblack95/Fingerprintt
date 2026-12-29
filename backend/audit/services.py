"""Central audit-trail writer. Audit failures must never break business flows."""

import logging
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from django.contrib.auth import get_user_model
from django.utils import timezone

from .models import AuditLog

logger = logging.getLogger(__name__)


def _as_user(candidate):
    """Return candidate only when it is a real dashboard User instance.

    Device API requests authenticate a lightweight ``DevicePrincipal`` object,
    which must never be assigned to the ``actor_user`` foreign key.
    """
    if candidate is None:
        return None
    UserModel = get_user_model()
    if isinstance(candidate, UserModel):
        return candidate if getattr(candidate, "is_authenticated", False) else None
    return None


def _request_device_id(request) -> str:
    if request is None:
        return ""
    device = getattr(request, "device", None)
    device_id = getattr(device, "device_id", "") if device is not None else ""
    if device_id:
        return str(device_id)
    principal = getattr(request, "user", None)
    if principal is not None and not _as_user(principal):
        return str(getattr(principal, "device_id", "") or "")
    return ""


def _json_safe(value):
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def client_ip(request) -> str:
    if request is None:
        return ""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return (
        request.META.get("REMOTE_ADDR", "")
        or request.META.get("HTTP_X_REAL_IP", "")
        or ""
    )[:64]


def source_channel_for(request) -> str:
    if request is None:
        return AuditLog.SourceChannel.SYSTEM
    if request.META.get("HTTP_X_DEVICE_API_KEY"):
        return AuditLog.SourceChannel.DEVICE_API
    path = getattr(request, "path", "") or ""
    if path.startswith("/admin"):
        return AuditLog.SourceChannel.DJANGO_ADMIN
    if request.META.get("HTTP_AUTHORIZATION", "").startswith("Bearer "):
        return AuditLog.SourceChannel.WEB_DASHBOARD
    return AuditLog.SourceChannel.API


def actor_label_for(user) -> str:
    if not user or not getattr(user, "is_authenticated", False):
        return ""
    full_name = user.get_full_name() if hasattr(user, "get_full_name") else ""
    return full_name or getattr(user, "username", "") or ""


def record_audit(
    *,
    action,
    outcome=AuditLog.Outcome.SUCCESS,
    actor=None,
    actor_type=None,
    actor_label="",
    target_type="",
    target_id="",
    target_label="",
    source_ip="",
    source_device_id="",
    source_channel="",
    old_value=None,
    new_value=None,
    reason="",
    metadata=None,
    request=None,
):
    """Create one immutable audit row. Any error is logged and swallowed."""
    try:
        user = _as_user(actor)
        device_from_request = _request_device_id(request)
        if request is not None and user is None:
            user = _as_user(getattr(request, "user", None))
        if not source_device_id:
            source_device_id = device_from_request

        is_device_request = bool(
            source_device_id
            or (request is not None and request.META.get("HTTP_X_DEVICE_API_KEY"))
        )
        if actor_type is None:
            if user is not None:
                actor_type = AuditLog.ActorType.USER
            elif is_device_request:
                actor_type = AuditLog.ActorType.DEVICE
            else:
                actor_type = AuditLog.ActorType.SYSTEM

        label = (
            actor_label
            or actor_label_for(user)
            or source_device_id
            or ("Device" if is_device_request else "System")
        )
        channel = source_channel or source_channel_for(request)
        ip = source_ip or client_ip(request)

        return AuditLog.objects.create(
            timestamp=timezone.now(),
            actor_type=actor_type,
            actor_user=user,
            actor_label=label[:150],
            action=action,
            target_type=target_type or "",
            target_id=str(target_id or "")[:64],
            target_label=str(target_label or "")[:200],
            outcome=outcome,
            source_ip=ip,
            source_device_id=str(source_device_id or "")[:100],
            source_channel=channel,
            old_value=_json_safe(old_value),
            new_value=_json_safe(new_value),
            reason=str(reason or "")[:500],
            metadata=_json_safe(metadata),
        )
    except Exception:  # pragma: no cover - audit guard
        logger.exception("Could not write audit log for action %s", action)
        return None
