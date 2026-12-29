from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.dispatch import receiver

from .models import AuditLog
from .services import record_audit


def _is_admin_request(request) -> bool:
    path = getattr(request, "path", "") or ""
    return path.startswith("/admin")


@receiver(user_logged_in)
def record_admin_login(sender, request, user, **kwargs):
    """Log successful Django admin sign-ins (API JWT logins audit separately)."""
    if user is None or not _is_admin_request(request):
        return
    record_audit(
        action=AuditLog.Action.LOGIN,
        outcome=AuditLog.Outcome.SUCCESS,
        actor=user,
        actor_type=AuditLog.ActorType.USER,
        actor_label=getattr(user, "username", "") or "",
        request=request,
        target_type=AuditLog.TargetType.AUTH,
        target_id=getattr(user, "pk", ""),
        target_label=getattr(user, "username", "") or "",
        reason="User signed in to Django admin.",
        metadata={"via": "django_admin", "username": getattr(user, "username", "")},
    )


@receiver(user_login_failed)
def record_admin_login_failed(sender, credentials, request=None, **kwargs):
    """Log failed Django admin login attempts."""
    if not _is_admin_request(request):
        return
    username = ""
    if isinstance(credentials, dict):
        username = str(credentials.get("username", "") or "")
    record_audit(
        action=AuditLog.Action.LOGIN_FAILED,
        outcome=AuditLog.Outcome.FAILURE,
        actor_type=AuditLog.ActorType.SYSTEM,
        actor_label=username or "unknown",
        request=request,
        target_type=AuditLog.TargetType.AUTH,
        target_label=username or "unknown",
        reason="Django admin sign-in attempt failed.",
        metadata={"via": "django_admin", "username": username},
    )
