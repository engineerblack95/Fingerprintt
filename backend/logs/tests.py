from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from devices.models import Device
from members.models import FingerprintSlot, Member
from members.slots import sync_member_slot

from .models import EntryLog


class LogsReportAndSummaryTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="logsadmin",
            email="logsadmin@example.com",
            password="StrongPass!2026",
            is_staff=True,
            is_superuser=True,
        )
        self.reader = User.objects.create_user(
            username="logsreader",
            email="logsreader@example.com",
            password="StrongPass!2026",
        )
        self.device = Device.objects.create(
            device_id="ESP32-LOGS", location_name="Front Door"
        )
        self.member = Member.objects.create(
            username="logmember",
            full_name="Log Member",
            phone_number="+2348000000100",
            email="logmember@example.com",
            role=Member.Role.MEMBER,
            hardware_slot=5,
            photo="members/logmember.jpg",
        )
        sync_member_slot(self.member, source=FingerprintSlot.Source.MANUAL_ASSIGNMENT)
        self.log_member = EntryLog.objects.create(
            member=self.member,
            member_name=self.member.full_name,
            member_username=self.member.username,
            member_role=self.member.role,
            device=self.device,
            status=EntryLog.Status.MEMBER,
            hardware_slot=5,
            notification_sent_at=timezone.now(),
        )
        self.log_unknown = EntryLog.objects.create(
            device=self.device,
            status=EntryLog.Status.UNKNOWN,
            hardware_slot=99,
        )
        self.log_enrolled = EntryLog.objects.create(
            device=self.device,
            status=EntryLog.Status.ENROLLED,
            hardware_slot=5,
        )

    def test_dashboard_stats_includes_slot_summary(self):
        self.client.force_authenticate(self.reader)
        response = self.client.get("/api/dashboard/stats/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        slots = response.data["slots"]
        self.assertEqual(slots["total"], 127)
        self.assertEqual(slots["occupied"], 1)
        self.assertEqual(slots["available"], 126)
        self.assertIn("recent", slots)
        self.assertEqual(slots["recent"][0]["slot_number"], 5)

    def test_report_summary_returns_metadata_and_breakdowns(self):
        self.client.force_authenticate(self.reader)
        response = self.client.get("/api/logs/report-summary/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["total"], 3)
        counts = {row["status"]: row["count"] for row in response.data["by_status"]}
        self.assertEqual(counts["MEMBER"], 1)
        self.assertEqual(counts["UNKNOWN"], 1)
        self.assertEqual(counts["ENROLLED"], 1)
        self.assertEqual(response.data["devices"][0]["device_id"], "ESP32-LOGS")
        self.assertEqual(response.data["slots"]["occupied"], 1)
        self.assertIn("timezone", response.data)
        self.assertIn("generated_at", response.data)

    def test_report_summary_applies_status_filter(self):
        self.client.force_authenticate(self.reader)
        response = self.client.get("/api/logs/report-summary/?status=UNKNOWN")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["total"], 1)
        counts = {row["status"]: row["count"] for row in response.data["by_status"]}
        self.assertEqual(counts["UNKNOWN"], 1)
        self.assertEqual(counts["MEMBER"], 0)
        self.assertEqual(response.data["filters"]["status"], "UNKNOWN")

    def test_csv_export_is_admin_only_and_has_full_columns(self):
        self.client.force_authenticate(self.reader)
        forbidden = self.client.get("/api/logs/export/?filetype=csv")
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(self.admin)
        response = self.client.get("/api/logs/export/?filetype=csv&status=MEMBER")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("text/csv", response["Content-Type"])
        body = response.content.decode("utf-8-sig")
        header = body.splitlines()[0]
        for column in (
            "Timestamp (local)",
            "Timestamp (UTC)",
            "Status",
            "Access result / description",
            "Person",
            "Username",
            "Role",
            "Phone",
            "Email",
            "Device",
            "Device ID",
            "Hardware slot",
            "Source",
            "Notification",
        ):
            self.assertIn(column, header)
        # Filter must exclude the unknown / enrollment rows.
        self.assertEqual(len(body.strip().splitlines()), 2)
        self.assertIn("Log Member", body)
        self.assertIn("Owner alert sent", body)
        self.assertNotIn("Unknown person", body)

    def test_pdf_export_is_admin_only_and_returns_pdf(self):
        self.client.force_authenticate(self.reader)
        forbidden = self.client.get("/api/logs/export/?filetype=pdf")
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(self.admin)
        response = self.client.get("/api/logs/export/?filetype=pdf")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))

    def test_invalid_export_filetype_rejected(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get("/api/logs/export/?filetype=xlsx")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
