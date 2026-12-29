from django.conf import settings
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from audit.models import AuditLog
from logs.models import EntryLog
from members.models import FingerprintSlot, Member
from members.slots import sync_member_slot

from .models import Device, DeviceCommand


class DeviceSlotEnforcementTests(APITestCase):
    def setUp(self):
        self.device = Device.objects.create(
            device_id="ESP32-SLOT1", location_name="Side Gate"
        )
        self.admin = User.objects.create_user(
            username="devslotadmin",
            email="devslotadmin@example.com",
            password="StrongPass!2026",
            is_staff=True,
            is_superuser=True,
        )
        self.alice = Member.objects.create(
            username="alice2",
            full_name="Alice Two",
            phone_number="+2348000000201",
            email="alice2@example.com",
            role=Member.Role.MEMBER,
            hardware_slot=3,
            photo="members/alice2.jpg",
        )
        self.bob = Member.objects.create(
            username="bob2",
            full_name="Bob Two",
            phone_number="+2348000000202",
            email="bob2@example.com",
            role=Member.Role.VISITOR,
            photo="members/bob2.jpg",
        )
        sync_member_slot(self.alice, source=FingerprintSlot.Source.MANUAL_ASSIGNMENT)
        self.device_headers = {"HTTP_X_DEVICE_API_KEY": settings.DEVICE_API_KEY}
        self.device_client = self.client_class()

    def _post_device(self, path, payload):
        return self.device_client.post(
            path, payload, format="json", **self.device_headers
        )

    def test_remote_enroll_reserves_explicit_slot_and_completes(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"/api/devices/{self.device.pk}/enroll/",
            {"member_id": self.bob.pk, "slot_number": 11},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        command_id = response.data["command"]["id"]
        self.assertEqual(response.data["command"]["target_slot"], 11)
        reserved = FingerprintSlot.objects.get(slot_number=11)
        self.assertEqual(reserved.status, FingerprintSlot.Status.RESERVED)
        self.assertEqual(reserved.command_id, command_id)

        poll = self._post_device("/api/device/commands/", {"device_id": "ESP32-SLOT1"})
        self.assertEqual(poll.status_code, status.HTTP_200_OK)
        self.assertEqual(poll.data["commands"][0]["target_slot"], 11)

        result = self._post_device(
            "/api/device/commands/result/",
            {
                "device_id": "ESP32-SLOT1",
                "command_id": command_id,
                "success": True,
                "hardware_slot": 11,
            },
        )
        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["command"]["status"], "COMPLETED")
        occupied = FingerprintSlot.objects.get(slot_number=11)
        self.assertEqual(occupied.status, FingerprintSlot.Status.OCCUPIED)
        self.assertEqual(occupied.member_id, self.bob.pk)
        self.bob.refresh_from_db()
        self.assertEqual(self.bob.hardware_slot, 11)

    def test_remote_enroll_taken_slot_is_rejected(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"/api/devices/{self.device.pk}/enroll/",
            {"slot_number": 3},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Slot 3 is already taken by Alice Two", str(response.data))
        self.assertFalse(DeviceCommand.objects.filter(device=self.device).exists())

    def test_remote_enroll_member_with_existing_slot_is_rejected(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"/api/devices/{self.device.pk}/enroll/",
            {"member_id": self.alice.pk},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("already has a fingerprint enrolled", str(response.data))
        self.assertFalse(DeviceCommand.objects.filter(device=self.device).exists())

    def test_device_enrolled_event_on_taken_slot_returns_409(self):
        response = self._post_device(
            "/api/device/event/",
            {
                "device_id": "ESP32-SLOT1",
                "status": "ENROLLED",
                "hardware_slot": 3,
            },
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertTrue(response.data["slot_conflict"])
        self.assertIn("Slot 3 is already taken by Alice Two", response.data["detail"])
        self.assertFalse(EntryLog.objects.filter(status="ENROLLED").exists())
        conflict = AuditLog.objects.filter(action=AuditLog.Action.SLOT_CONFLICT).latest("timestamp")
        self.assertEqual(conflict.actor_type, AuditLog.ActorType.DEVICE)
        self.assertEqual(conflict.actor_label, "ESP32-SLOT1")
        self.assertIsNone(conflict.actor_user_id)

    def test_device_enrolled_event_occupies_free_slot_and_audits(self):
        response = self._post_device(
            "/api/device/event/",
            {
                "device_id": "ESP32-SLOT1",
                "status": "ENROLLED",
                "hardware_slot": 15,
            },
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        row = FingerprintSlot.objects.get(slot_number=15)
        self.assertEqual(row.status, FingerprintSlot.Status.OCCUPIED)
        self.assertIsNone(row.member_id)
        self.assertEqual(row.source, FingerprintSlot.Source.PHYSICAL_BUTTON)
        self.assertTrue(
            AuditLog.objects.filter(
                action=AuditLog.Action.ENROLL_SUCCESS,
                target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                target_id="15",
            ).exists()
        )

    def test_access_events_create_grant_and_deny_audit_rows(self):
        self._post_device(
            "/api/device/event/",
            {
                "device_id": "ESP32-SLOT1",
                "status": "MEMBER",
                "hardware_slot": 3,
            },
        )
        deny = self._post_device(
            "/api/device/event/",
            {
                "device_id": "ESP32-SLOT1",
                "status": "UNKNOWN",
            },
        )
        self.assertEqual(deny.status_code, status.HTTP_201_CREATED)
        grant = AuditLog.objects.filter(action=AuditLog.Action.GRANT).latest("timestamp")
        self.assertEqual(grant.actor_type, AuditLog.ActorType.DEVICE)
        self.assertEqual(grant.target_label, "Alice Two")
        denied = AuditLog.objects.filter(action=AuditLog.Action.DENY).latest("timestamp")
        self.assertEqual(denied.outcome, AuditLog.Outcome.DENIED)
        self.assertEqual(denied.actor_label, "ESP32-SLOT1")

    def test_command_result_conflict_marks_failed_and_releases_reservation(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"/api/devices/{self.device.pk}/enroll/",
            {"slot_number": 21},
            format="json",
        )
        command_id = response.data["command"]["id"]
        self._post_device("/api/device/commands/", {"device_id": "ESP32-SLOT1"})

        # Simulate another person already owning the slot reported by the device.
        carol = Member.objects.create(
            username="carol2",
            full_name="Carol Two",
            phone_number="+2348000000203",
            email="carol2@example.com",
            role=Member.Role.MEMBER,
            hardware_slot=22,
            photo="members/carol2.jpg",
        )
        sync_member_slot(carol, source=FingerprintSlot.Source.MANUAL_ASSIGNMENT)
        result = self._post_device(
            "/api/device/commands/result/",
            {
                "device_id": "ESP32-SLOT1",
                "command_id": command_id,
                "success": True,
                "hardware_slot": 22,
            },
        )
        self.assertEqual(result.status_code, status.HTTP_409_CONFLICT)
        command = DeviceCommand.objects.get(pk=command_id)
        self.assertEqual(command.status, DeviceCommand.Status.FAILED)
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=21).exists())
