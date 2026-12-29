from datetime import datetime, time

from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework import mixins, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated

from accounts.permissions import IsAdministrator

from .models import AuditLog
from .serializers import AuditLogSerializer


def _parse_date_bound(value, field, end_of_day=False):
    # Check date-only values first: newer Django versions also accept
    # "YYYY-MM-DD" in parse_datetime(), which would otherwise skip the
    # end-of-day expansion and exclude the whole "To date" day from results.
    d = parse_date(value)
    if d is not None:
        moment = time.max if end_of_day else time.min
        return timezone.make_aware(
            datetime.combine(d, moment), timezone.get_current_timezone()
        )
    dt = parse_datetime(value)
    if dt is not None:
        if timezone.is_naive(dt):
            dt = timezone.make_aware(dt, timezone.get_current_timezone())
        return dt
    raise ValidationError({field: "Use an ISO date (YYYY-MM-DD) or ISO datetime."})


class AuditLogViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """GET /api/audit-logs/ - immutable audit trail (administrator only)."""

    permission_classes = [IsAuthenticated, IsAdministrator]
    serializer_class = AuditLogSerializer
    queryset = AuditLog.objects.all()

    def get_queryset(self):
        queryset = super().get_queryset()
        params = self.request.query_params

        for param, field in (
            ("action", "action"),
            ("outcome", "outcome"),
            ("actor_type", "actor_type"),
            ("target_type", "target_type"),
            ("source_channel", "source_channel"),
        ):
            value = params.get(param, "").strip()
            if value:
                queryset = queryset.filter(**{field: value.upper()})

        actor = params.get("actor", "").strip()
        if actor:
            queryset = queryset.filter(
                Q(actor_label__icontains=actor)
                | Q(actor_user__username__icontains=actor)
                | Q(source_device_id__icontains=actor)
            )

        date_from = params.get("date_from", "").strip()
        if date_from:
            queryset = queryset.filter(
                timestamp__gte=_parse_date_bound(date_from, "date_from")
            )
        date_to = params.get("date_to", "").strip()
        if date_to:
            queryset = queryset.filter(
                timestamp__lte=_parse_date_bound(date_to, "date_to", end_of_day=True)
            )

        search = params.get("search", "").strip()
        if search:
            queryset = queryset.filter(
                Q(actor_label__icontains=search)
                | Q(actor_user__username__icontains=search)
                | Q(actor_user__first_name__icontains=search)
                | Q(actor_user__last_name__icontains=search)
                | Q(action__icontains=search)
                | Q(outcome__icontains=search)
                | Q(target_type__icontains=search)
                | Q(target_label__icontains=search)
                | Q(target_id__icontains=search)
                | Q(reason__icontains=search)
                | Q(source_device_id__icontains=search)
                | Q(source_ip__icontains=search)
                | Q(source_channel__icontains=search)
            )

        return queryset
