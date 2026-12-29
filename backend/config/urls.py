"""Root URL configuration."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path
from django.views.decorators.cache import never_cache

from notifications.views import EmailKeyView, EmailStatusView, EmailTestView

admin.site.site_header = "Fingerprint Access Control"
admin.site.site_title = "Fingerprint Access Control"
admin.site.index_title = "Administration"


@never_cache
def health(request):
    """Unauthenticated liveness probe with the deployed build identifier.

    Render injects ``RENDER_GIT_COMMIT``/``RENDER_GIT_BRANCH``. Exposing only
    the short commit hash and whether email can send makes it possible to
    confirm *which* code is live without revealing any secret.
    """
    commit = (settings.GIT_COMMIT or "")[:7] or "dev"
    backend = settings.EMAIL_BACKEND or ""
    email_key_fingerprint = "missing"
    email_key_source = "missing"
    if "brevo_api" in backend:
        try:
            from notifications.credentials import (
                get_brevo_api_key,
                get_stored_api_key,
            )
            from notifications.diagnostics import key_fingerprint

            key = get_brevo_api_key()
            email_configured = bool(key)
            email_key_fingerprint = key_fingerprint(key)
            email_key_source = (
                "database"
                if get_stored_api_key()
                else "environment" if key else "missing"
            )
        except Exception:  # noqa: BLE001 - health must never fail on DB issues
            email_configured = bool(settings.BREVO_API_KEY)
            email_key_source = "environment" if email_configured else "missing"
    else:
        email_configured = not backend.endswith("console.EmailBackend")

    try:
        from django.db import connection

        from devices.models import DeviceCommand

        remote_enrollment_ready = (
            DeviceCommand._meta.db_table
            in connection.introspection.table_names()
        )
    except Exception:  # noqa: BLE001 - health must never fail on DB issues
        remote_enrollment_ready = False

    return JsonResponse(
        {
            "status": "ok",
            "commit": commit,
            "branch": settings.GIT_BRANCH or "local",
            "email_backend": backend.rsplit(".", 1)[-1],
            "email_configured": email_configured,
            "email_key_fingerprint": email_key_fingerprint,
            "email_key_source": email_key_source,
            "remote_enrollment_ready": remote_enrollment_ready,
            "frontend_url": settings.FRONTEND_URL,
        }
    )


@never_cache
def root(request):
    """Friendly landing response for the deployed backend root URL.

    The API itself lives under ``/api/``; returning a small JSON document keeps
    ``https://<backend-host>/`` from showing Django's default 404 page when
    someone checks whether the service is alive.
    """
    return JsonResponse(
        {
            "service": "Fingerprint Access Control API",
            "status": "ok",
            "health": "/api/health/",
            "admin": "/admin/",
        }
    )


urlpatterns = [
    path("", root, name="root"),
    path("api/health/", health, name="health"),
    path(
        "api/notifications/status/",
        EmailStatusView.as_view(),
        name="email-status",
    ),
    path(
        "api/notifications/key/",
        EmailKeyView.as_view(),
        name="email-key",
    ),
    path(
        "api/notifications/test/",
        EmailTestView.as_view(),
        name="email-test",
    ),
    path("admin/", admin.site.urls),
    path("api/auth/", include("accounts.urls")),
    path("api/", include("members.urls")),
    path("api/", include("devices.urls")),
    path("api/", include("logs.urls")),
    path("api/", include("audit.urls")),
    path("api/device/", include("devices.device_urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
