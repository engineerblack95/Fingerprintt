from datetime import timedelta

from django.conf import settings
from django.contrib.admin.sites import AdminSite
from django.test import RequestFactory, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from members.models import Member

from .admin import DeviceCommandAdmin

from .models import Device, DeviceCommand


class RemoteEnrollmentTests(APITestCase):
    def setUp(self):
        self.device, _ = Device.objects.get_or_create(
            device_id="ESP32-01",
            defaults={"location_name": "Main Entrance"},
        )
        self.admin = User.objects.create_user(
            username="admin",
            email="admin@example.com",
            password="StrongPass!2026",
            is_staff=True,
            is_superuser=True,
        )
        self.member = User.objects.create_user(
            username="reader",
            email="reader@example.com",
            password="StrongPass!2026",
        )
        self.device_headers = {"HTTP_X_DEVICE_API_KEY": settings.DEVICE_API_KEY}

    def _admin_client(self):
        self.client.force_authenticate(self.admin)
        return self.client

    def _poll(self, device_id="ESP32-01"):
        return self.client.post(
            "/api/device/commands/",
            {"device_id": device_id},
            format="json",
            **self.device_headers,
        )

    def test_command_created_without_expiry_gets_default_deadline(self):
        command = DeviceCommand.objects.create(device=self.device)

        self.assertIsNotNone(command.expires_at)
        self.assertGreater(command.expires_at, timezone.now())

    def test_admin_add_form_exposes_expiry_with_default(self):
        model_admin = DeviceCommandAdmin(DeviceCommand, AdminSite())
        request = RequestFactory().get("/admin/devices/devicecommand/add/")
        request.user = self.admin
        form = model_admin.get_form(request)()

        self.assertIn("expires_at", form.fields)
        self.assertIsNotNone(form.fields["expires_at"].initial)

    def test_admin_queues_command_then_device_polls_and_reports_result(self):
        client = self._admin_client()
        response = client.post(f"/api/devices/{self.device.pk}/enroll/")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["command"]["status"], "PENDING")
        command_id = response.data["command"]["id"]

        device_client = self.client_class()
        poll = device_client.post(
            "/api/device/commands/",
            {"device_id": "ESP32-01"},
            format="json",
            **self.device_headers,
        )
        self.assertEqual(poll.status_code, status.HTTP_200_OK)
        self.assertEqual(len(poll.data["commands"]), 1)
        self.assertEqual(poll.data["commands"][0]["id"], command_id)

        # The command is claimed exactly once.
        second_poll = device_client.post(
            "/api/device/commands/",
            {"device_id": "ESP32-01"},
            format="json",
            **self.device_headers,
        )
        self.assertEqual(second_poll.data["commands"], [])

        result = device_client.post(
            "/api/device/commands/result/",
            {
                "device_id": "ESP32-01",
                "command_id": command_id,
                "success": True,
                "hardware_slot": 4,
            },
            format="json",
            **self.device_headers,
        )
        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["command"]["status"], "COMPLETED")
        self.assertEqual(result.data["command"]["hardware_slot"], 4)

        devices = client.get("/api/devices/")
        self.assertEqual(devices.status_code, status.HTTP_200_OK)
        device = devices.data["results"][0]
        self.assertEqual(device["remote_enrollment"]["status"], "COMPLETED")
        self.assertEqual(device["remote_enrollment"]["hardware_slot"], 4)

        self.device.refresh_from_db()
        self.assertTrue(self.device.is_online)
        self.assertIsNotNone(self.device.last_seen_at)

    def test_non_admin_cannot_queue_remote_enrollment(self):
        self.client.force_authenticate(self.member)
        response = self.client.post(f"/api/devices/{self.device.pk}/enroll/")

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(DeviceCommand.objects.exists())

    def test_poll_requires_device_api_key(self):
        response = self.client.post(
            "/api/device/commands/",
            {"device_id": "ESP32-01"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_duplicate_while_active_returns_existing_command(self):
        client = self._admin_client()
        first = client.post(f"/api/devices/{self.device.pk}/enroll/")
        second = client.post(f"/api/devices/{self.device.pk}/enroll/")

        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(
            second.data["command"]["id"], first.data["command"]["id"]
        )
        self.assertEqual(DeviceCommand.objects.count(), 1)

    def test_expired_command_is_not_delivered(self):
        client = self._admin_client()
        response = client.post(f"/api/devices/{self.device.pk}/enroll/")
        command = DeviceCommand.objects.get(pk=response.data["command"]["id"])
        command.expires_at = timezone.now() - timedelta(seconds=1)
        command.save(update_fields=["expires_at"])

        device_client = self.client_class()
        poll = device_client.post(
            "/api/device/commands/",
            {"device_id": "ESP32-01"},
            format="json",
            **self.device_headers,
        )
        self.assertEqual(poll.data["commands"], [])
        command.refresh_from_db()
        self.assertEqual(command.status, DeviceCommand.Status.EXPIRED)

        devices = client.get("/api/devices/")
        self.assertEqual(
            devices.data["results"][0]["remote_enrollment"]["status"], "EXPIRED"
        )

    def test_success_result_requires_hardware_slot(self):
        client = self._admin_client()
        response = client.post(f"/api/devices/{self.device.pk}/enroll/")
        command_id = response.data["command"]["id"]

        device_client = self.client_class()
        device_client.post(
            "/api/device/commands/",
            {"device_id": "ESP32-01"},
            format="json",
            **self.device_headers,
        )
        result = device_client.post(
            "/api/device/commands/result/",
            {
                "device_id": "ESP32-01",
                "command_id": command_id,
                "success": True,
            },
            format="json",
            **self.device_headers,
        )
        self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)

    @override_settings(DEVICE_COMMAND_TTL_SECONDS=180)
    def test_failed_result_marks_command_failed(self):
        client = self._admin_client()
        response = client.post(f"/api/devices/{self.device.pk}/enroll/")
        command_id = response.data["command"]["id"]

        device_client = self.client_class()
        device_client.post(
            "/api/device/commands/",
            {"device_id": "ESP32-01"},
            format="json",
            **self.device_headers,
        )
        result = device_client.post(
            "/api/device/commands/result/",
            {
                "device_id": "ESP32-01",
                "command_id": command_id,
                "success": False,
                "detail": "Fingerprint mismatch.",
            },
            format="json",
            **self.device_headers,
        )
        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["command"]["status"], "FAILED")
        self.assertEqual(result.data["command"]["detail"], "Fingerprint mismatch.")

    def _create_member(self, **kwargs):
        defaults = {
            "username": "person",
            "full_name": "Amina Keza",
            "phone_number": "+250788000000",
            "email": "amina@example.com",
            "photo": "members/test.jpg",
        }
        defaults.update(kwargs)
        return Member.objects.create(**defaults)

    def test_mapped_slot_returns_role_specific_lcd_text(self):
        member = self._create_member(role=Member.Role.VISITOR, hardware_slot=7)
        response = self.client.post(
            "/api/device/event/",
            {
                "device_id": "ESP32-01",
                "status": "MEMBER",
                "member_id": 7,
                "hardware_slot": 7,
            },
            format="json",
            **self.device_headers,
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["status"], "VISITOR")
        self.assertEqual(response.data["member"]["id"], member.pk)
        self.assertEqual(response.data["role"], "VISITOR")
        self.assertEqual(response.data["lcd_line1"], "VISITOR ACCESS")
        self.assertEqual(response.data["lcd_line2"], "Welcome Amina")

    def test_unmapped_slot_is_reported_as_unknown_person(self):
        response = self.client.post(
            "/api/device/event/",
            {
                "device_id": "ESP32-01",
                "status": "MEMBER",
                "member_id": 99,
                "hardware_slot": 99,
            },
            format="json",
            **self.device_headers,
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["status"], "UNKNOWN")
        self.assertIsNone(response.data["member"])
        self.assertEqual(response.data["lcd_line1"], "UNKNOWN PERSON")
        self.assertEqual(response.data["lcd_line2"], "Access denied")

    def test_remote_enrollment_assigns_selected_member_to_reported_slot(self):
        member = self._create_member(role=Member.Role.MEMBER)
        client = self._admin_client()
        response = client.post(
            f"/api/devices/{self.device.pk}/enroll/",
            {"member_id": member.pk},
            format="json",
        )
        command_id = response.data["command"]["id"]

        device_client = self.client_class()
        device_client.post(
            "/api/device/commands/",
            {"device_id": "ESP32-01"},
            format="json",
            **self.device_headers,
        )
        result = device_client.post(
            "/api/device/commands/result/",
            {
                "device_id": "ESP32-01",
                "command_id": command_id,
                "success": True,
                "hardware_slot": 12,
            },
            format="json",
            **self.device_headers,
        )

        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["command"]["member_id"], member.pk)
        member.refresh_from_db()
        self.assertEqual(member.hardware_slot, 12)

    def test_existing_hardware_enrolled_event_still_works(self):
        response = self.client.post(
            "/api/device/event/",
            {
                "device_id": "ESP32-01",
                "status": "ENROLLED",
                "member_id": 5,
            },
            format="json",
            **self.device_headers,
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["status"], "ENROLLED")
        self.assertEqual(response.data["hardware_slot"], 5)
