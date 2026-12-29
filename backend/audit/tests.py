from datetime import timedelta

from django.contrib.admin.sites import AdminSite
from django.test import RequestFactory
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User

from .admin import AuditLogAdmin
from .models import AuditLog
from .services import record_audit


class AuditLogApiTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="auditadmin",
            email="auditadmin@example.com",
            password="StrongPass!2026",
            is_staff=True,
            is_superuser=True,
        )
        self.reader = User.objects.create_user(
            username="auditreader",
            email="auditreader@example.com",
            password="StrongPass!2026",
        )
        self.log = record_audit(
            action=AuditLog.Action.CREATE,
            actor=self.admin,
            actor_type=AuditLog.ActorType.USER,
            target_type=AuditLog.TargetType.MEMBER,
            target_id="1",
            target_label="Jane Doe",
            old_value=None,
            new_value={"full_name": "Jane Doe"},
            reason="Registered a new person.",
            metadata={"source": "test"},
        )

    def test_admin_can_list_audit_logs(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get("/api/audit-logs/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)
        row = response.data["results"][0]
        self.assertEqual(row["action"], "CREATE")
        self.assertEqual(row["actor_label"], "auditadmin")
        self.assertEqual(row["new_value"], {"full_name": "Jane Doe"})

    def test_read_only_account_is_forbidden(self):
        self.client.force_authenticate(self.reader)
        response = self.client.get("/api/audit-logs/")

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_anonymous_is_unauthorized(self):
        response = self.client.get("/api/audit-logs/")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_filters_and_search(self):
        self.client.force_authenticate(self.admin)

        by_action = self.client.get("/api/audit-logs/?action=CREATE")
        self.assertEqual(by_action.data["count"], 1)

        by_wrong_action = self.client.get("/api/audit-logs/?action=DELETE")
        self.assertEqual(by_wrong_action.data["count"], 0)

        by_search = self.client.get("/api/audit-logs/?search=Jane")
        self.assertEqual(by_search.data["count"], 1)

        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        by_date = self.client.get(f"/api/audit-logs/?date_from={tomorrow}")
        self.assertEqual(by_date.data["count"], 0)

        today = timezone.localdate().isoformat()
        same_day = self.client.get(
            f"/api/audit-logs/?date_from={today}&date_to={today}"
        )
        self.assertEqual(same_day.data["count"], 1)

        by_outcome_search = self.client.get("/api/audit-logs/?search=success")
        self.assertEqual(by_outcome_search.data["count"], 1)

        combined = self.client.get(
            "/api/audit-logs/?action=CREATE&outcome=SUCCESS&actor_type=USER"
        )
        self.assertEqual(combined.data["count"], 1)

    def test_audit_rows_are_immutable_in_django_admin(self):
        model_admin = AuditLogAdmin(AuditLog, AdminSite())
        request = RequestFactory().get("/admin/audit/auditlog/")
        request.user = self.admin

        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request, self.log))
        self.assertFalse(model_admin.has_delete_permission(request, self.log))


class AuthAuditTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="auditlogin",
            email="auditlogin@example.com",
            password="StrongPass!2026",
        )

    def test_successful_login_creates_audit_row(self):
        response = self.client.post(
            "/api/auth/login/",
            {"username": "auditlogin", "password": "StrongPass!2026"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        row = AuditLog.objects.filter(action=AuditLog.Action.LOGIN).latest("timestamp")
        self.assertEqual(row.actor_user_id, self.user.pk)
        self.assertEqual(row.actor_type, AuditLog.ActorType.USER)
        self.assertEqual(row.outcome, AuditLog.Outcome.SUCCESS)

    def test_failed_login_creates_failure_audit_row(self):
        response = self.client.post(
            "/api/auth/login/",
            {"username": "auditlogin", "password": "WrongPassword!"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        row = AuditLog.objects.filter(action=AuditLog.Action.LOGIN_FAILED).latest("timestamp")
        self.assertEqual(row.outcome, AuditLog.Outcome.FAILURE)
        self.assertIn("auditlogin", row.actor_label)
