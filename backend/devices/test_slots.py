from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from audit.models import AuditLog
from logs.models import EntryLog
from members.models import FingerprintSlot, FingerprintTemplate, Member
from members.slots import reserve_slot, sync_member_slot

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

    def test_remote_enroll_event_does_not_occupy_slot_until_result_success(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"/api/devices/{self.device.pk}/enroll/",
            {"member_id": self.bob.pk, "slot_number": 11},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        command_id = response.data["command"]["id"]
        self._post_device("/api/device/commands/", {"device_id": "ESP32-SLOT1"})

        event = self._post_device(
            "/api/device/event/",
            {
                "device_id": "ESP32-SLOT1",
                "status": "ENROLLED",
                "hardware_slot": 11,
            },
        )
        self.assertEqual(event.status_code, status.HTTP_200_OK)
        # The event only confirms the sensor stored a template; the command
        # result is authoritative before the slot is marked occupied.
        reserved = FingerprintSlot.objects.get(slot_number=11)
        self.assertEqual(reserved.status, FingerprintSlot.Status.RESERVED)
        self.assertEqual(reserved.member_id, None)
        self.bob.refresh_from_db()
        self.assertIsNone(self.bob.hardware_slot)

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
        occupied = FingerprintSlot.objects.get(slot_number=11)
        self.assertEqual(occupied.status, FingerprintSlot.Status.OCCUPIED)
        self.assertEqual(occupied.member_id, self.bob.pk)
        self.bob.refresh_from_db()
        self.assertEqual(self.bob.hardware_slot, 11)

    def test_failed_remote_enroll_after_event_releases_slot(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"/api/devices/{self.device.pk}/enroll/",
            {"member_id": self.bob.pk, "slot_number": 12},
            format="json",
        )
        command_id = response.data["command"]["id"]
        self._post_device("/api/device/commands/", {"device_id": "ESP32-SLOT1"})
        self._post_device(
            "/api/device/event/",
            {
                "device_id": "ESP32-SLOT1",
                "status": "ENROLLED",
                "hardware_slot": 12,
            },
        )
        result = self._post_device(
            "/api/device/commands/result/",
            {
                "device_id": "ESP32-SLOT1",
                "command_id": command_id,
                "success": False,
                "detail": "The two fingerprints did not match.",
            },
        )
        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["command"]["status"], "FAILED")
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=12).exists())
        self.bob.refresh_from_db()
        self.assertIsNone(self.bob.hardware_slot)

    def test_expired_delivered_enrollment_result_is_rejected_and_releases_slot(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"/api/devices/{self.device.pk}/enroll/",
            {"member_id": self.bob.pk, "slot_number": 13},
            format="json",
        )
        command_id = response.data["command"]["id"]
        self._post_device("/api/device/commands/", {"device_id": "ESP32-SLOT1"})
        command = DeviceCommand.objects.get(pk=command_id)
        command.expires_at = timezone.now() - timedelta(seconds=1)
        command.save(update_fields=["expires_at"])
        result = self._post_device(
            "/api/device/commands/result/",
            {
                "device_id": "ESP32-SLOT1",
                "command_id": command_id,
                "success": True,
                "hardware_slot": 13,
            },
        )
        self.assertEqual(result.status_code, status.HTTP_409_CONFLICT)
        command.refresh_from_db()
        self.assertEqual(command.status, DeviceCommand.Status.EXPIRED)
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=13).exists())
        self.bob.refresh_from_db()
        self.assertIsNone(self.bob.hardware_slot)

    def test_expired_delivered_enrollment_event_does_not_occupy_slot(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f"/api/devices/{self.device.pk}/enroll/",
            {"member_id": self.bob.pk, "slot_number": 14},
            format="json",
        )
        command_id = response.data["command"]["id"]
        self._post_device("/api/device/commands/", {"device_id": "ESP32-SLOT1"})
        command = DeviceCommand.objects.get(pk=command_id)
        command.expires_at = timezone.now() - timedelta(seconds=1)
        command.save(update_fields=["expires_at"])

        event = self._post_device(
            "/api/device/event/",
            {
                "device_id": "ESP32-SLOT1",
                "status": "ENROLLED",
                "hardware_slot": 14,
            },
        )
        self.assertEqual(event.status_code, status.HTTP_409_CONFLICT)
        command.refresh_from_db()
        self.assertEqual(command.status, DeviceCommand.Status.EXPIRED)
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=14).exists())
        self.bob.refresh_from_db()
        self.assertIsNone(self.bob.hardware_slot)

    def test_admin_slot_delete_removes_everything_immediately_and_queues_sensor_erase(self):
        FingerprintTemplate.objects.create(
            member=self.alice, template_data=b"encrypted-template"
        )
        historical = EntryLog.objects.create(
            device=self.device,
            status=EntryLog.Status.MEMBER,
            member=self.alice,
            member_name=self.alice.full_name,
            hardware_slot=3,
        )
        self.client.force_authenticate(self.admin)
        response = self.client.post("/api/fingerprint-slots/3/delete/", {"device_id": "ESP32-SLOT1"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(response.data["slot_deleted"])
        self.assertEqual(response.data["slot_number"], 3)
        command_id = response.data["command"]["id"]
        self.assertEqual(response.data["command"]["command"], "DELETE_SLOT")
        self.assertEqual(response.data["command"]["target_slot"], 3)
        self.assertEqual(response.data["device_id"], "ESP32-SLOT1")

        # The slot disappears from the system immediately, before the device
        # has polled or confirmed the physical erase.
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=3).exists())
        self.alice.refresh_from_db()
        self.assertIsNone(self.alice.hardware_slot)
        self.assertFalse(FingerprintTemplate.objects.filter(member=self.alice).exists())
        self.assertTrue(EntryLog.objects.filter(pk=historical.pk).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                action=AuditLog.Action.SLOT_DELETE_QUEUE,
                target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                target_id="3",
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action=AuditLog.Action.SLOT_DELETE,
                target_type=AuditLog.TargetType.FINGERPRINT_SLOT,
                target_id="3",
            ).exists()
        )

        poll = self._post_device("/api/device/commands/", {"device_id": "ESP32-SLOT1"})
        self.assertEqual(poll.status_code, status.HTTP_200_OK)
        delivered = poll.data["commands"][0]
        self.assertEqual(delivered["command"], "DELETE_SLOT")
        self.assertEqual(delivered["target_slot"], 3)

        result = self._post_device(
            "/api/device/commands/result/",
            {
                "device_id": "ESP32-SLOT1",
                "command_id": command_id,
                "success": True,
                "hardware_slot": 3,
            },
        )
        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["command"]["status"], "COMPLETED")
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=3).exists())
        self.alice.refresh_from_db()
        self.assertIsNone(self.alice.hardware_slot)
        self.assertFalse(FingerprintTemplate.objects.filter(member=self.alice).exists())
        self.assertTrue(EntryLog.objects.filter(pk=historical.pk).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                action=AuditLog.Action.COMMAND_RESULT,
                target_type=AuditLog.TargetType.COMMAND,
                target_id=str(command_id),
            ).exists()
        )

    def test_slot_delete_is_admin_only(self):
        reader = User.objects.create_user(
            username="slotreader",
            email="slotreader@example.com",
            password="StrongPass!2026",
        )
        self.client.force_authenticate(reader)
        response = self.client.post("/api/fingerprint-slots/3/delete/", {"device_id": "ESP32-SLOT1"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(
            DeviceCommand.objects.filter(command=DeviceCommand.Command.DELETE_SLOT).exists()
        )

    def test_unassigned_occupied_slot_can_be_deleted(self):
        FingerprintSlot.objects.create(
            slot_number=40,
            status=FingerprintSlot.Status.OCCUPIED,
            member=None,
            device=self.device,
            source=FingerprintSlot.Source.PHYSICAL_BUTTON,
        )
        self.client.force_authenticate(self.admin)
        response = self.client.post("/api/fingerprint-slots/40/delete/", {"device_id": "ESP32-SLOT1"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        command_id = response.data["command"]["id"]
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=40).exists())
        self._post_device("/api/device/commands/", {"device_id": "ESP32-SLOT1"})
        result = self._post_device(
            "/api/device/commands/result/",
            {
                "device_id": "ESP32-SLOT1",
                "command_id": command_id,
                "success": True,
                "hardware_slot": 40,
            },
        )
        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["command"]["status"], "COMPLETED")
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=40).exists())

    def test_failed_sensor_delete_keeps_system_slot_deleted(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post("/api/fingerprint-slots/3/delete/", {"device_id": "ESP32-SLOT1"}, format="json")
        command_id = response.data["command"]["id"]
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=3).exists())
        self._post_device("/api/device/commands/", {"device_id": "ESP32-SLOT1"})
        result = self._post_device(
            "/api/device/commands/result/",
            {
                "device_id": "ESP32-SLOT1",
                "command_id": command_id,
                "success": False,
                "detail": "Could not erase sensor slot 3.",
            },
        )
        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["command"]["status"], "FAILED")
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=3).exists())
        self.alice.refresh_from_db()
        self.assertIsNone(self.alice.hardware_slot)

    def test_reserved_slot_cannot_be_deleted(self):
        command = DeviceCommand.objects.create(
            device=self.device,
            command=DeviceCommand.Command.ENROLL,
            target_slot=50,
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        reserve_slot(50, command)
        self.client.force_authenticate(self.admin)
        response = self.client.post("/api/fingerprint-slots/50/delete/", {"device_id": "ESP32-SLOT1"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertIn("reserved for an active enrollment", response.data["detail"])
        self.assertFalse(
            DeviceCommand.objects.filter(command=DeviceCommand.Command.DELETE_SLOT).exists()
        )

    def test_expired_delete_command_does_not_restore_deleted_slot(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post("/api/fingerprint-slots/3/delete/", {"device_id": "ESP32-SLOT1"}, format="json")
        command = DeviceCommand.objects.get(pk=response.data["command"]["id"])
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=3).exists())
        command.expires_at = timezone.now() - timedelta(seconds=1)
        command.save(update_fields=["expires_at"])
        poll = self._post_device("/api/device/commands/", {"device_id": "ESP32-SLOT1"})
        self.assertEqual(poll.data["commands"], [])
        command.refresh_from_db()
        self.assertEqual(command.status, DeviceCommand.Status.EXPIRED)
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=3).exists())
        self.alice.refresh_from_db()
        self.assertIsNone(self.alice.hardware_slot)

    def test_repeated_delete_while_active_returns_same_command(self):
        self.client.force_authenticate(self.admin)
        first = self.client.post("/api/fingerprint-slots/3/delete/", {"device_id": "ESP32-SLOT1"}, format="json")
        second = self.client.post("/api/fingerprint-slots/3/delete/", {"device_id": "ESP32-SLOT1"}, format="json")
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertTrue(second.data["slot_deleted"])
        self.assertEqual(
            second.data["command"]["id"], first.data["command"]["id"]
        )
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=3).exists())
        self.assertEqual(
            DeviceCommand.objects.filter(
                command=DeviceCommand.Command.DELETE_SLOT
            ).count(),
            1,
        )

    def test_legacy_historical_slot_deletes_with_numeric_device_pk(self):
        Device.objects.create(device_id="ESP32-SLOT2", location_name="Back Door")
        FingerprintSlot.objects.create(
            slot_number=33,
            status=FingerprintSlot.Status.OCCUPIED,
            member=None,
            device=None,
            source=FingerprintSlot.Source.HISTORICAL_IMPORT,
        )
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            "/api/fingerprint-slots/33/delete/",
            {"device_id": str(self.device.pk)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["device_id"], "ESP32-SLOT1")
        self.assertTrue(response.data["slot_deleted"])
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=33).exists())
