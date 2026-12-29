from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from audit.models import AuditLog
from members.models import FingerprintSlot, Member
from members.slots import (
    SlotConflict,
    release_slot,
    reserve_slot,
    slot_summary,
    sync_member_slot,
)


class SlotRegistryApiTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="slotsadmin",
            email="slotsadmin@example.com",
            password="StrongPass!2026",
            is_staff=True,
            is_superuser=True,
        )
        self.reader = User.objects.create_user(
            username="slotsreader",
            email="slotsreader@example.com",
            password="StrongPass!2026",
        )
        self.alice = Member.objects.create(
            username="alice",
            full_name="Alice Member",
            phone_number="+2348000000001",
            email="alice@example.com",
            role=Member.Role.MEMBER,
            hardware_slot=1,
            photo="members/alice.jpg",
        )
        self.bob = Member.objects.create(
            username="bob",
            full_name="Bob Visitor",
            phone_number="+2348000000002",
            email="bob@example.com",
            role=Member.Role.VISITOR,
            photo="members/bob.jpg",
        )
        sync_member_slot(self.alice, source=FingerprintSlot.Source.MANUAL_ASSIGNMENT)

    def test_member_slot_sync_creates_registry_row(self):
        row = FingerprintSlot.objects.get(slot_number=1)
        self.assertEqual(row.status, FingerprintSlot.Status.OCCUPIED)
        self.assertEqual(row.member_id, self.alice.pk)

    def test_slot_map_lists_all_127_slots(self):
        self.client.force_authenticate(self.reader)
        response = self.client.get("/api/fingerprint-slots/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["total"], 127)
        self.assertEqual(response.data["occupied"], 1)
        self.assertEqual(response.data["available"], 126)
        self.assertEqual(len(response.data["slots"]), 127)
        slot_one = response.data["slots"][0]
        self.assertEqual(slot_one["status"], "OCCUPIED")
        self.assertEqual(slot_one["member_name"], "Alice Member")
        self.assertEqual(response.data["slots"][1]["status"], "FREE")

    def test_update_member_to_taken_slot_is_blocked_with_clear_error(self):
        self.client.force_authenticate(self.admin)
        response = self.client.patch(
            f"/api/members/{self.bob.pk}/",
            {"hardware_slot": 1},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        detail = str(response.data)
        self.assertIn("Slot 1 is already taken by Alice Member", detail)
        self.bob.refresh_from_db()
        self.assertIsNone(self.bob.hardware_slot)
        self.assertTrue(
            AuditLog.objects.filter(action=AuditLog.Action.SLOT_CONFLICT).exists()
        )

    def test_update_member_to_free_slot_creates_and_releases_rows(self):
        self.client.force_authenticate(self.admin)
        response = self.client.patch(
            f"/api/members/{self.bob.pk}/",
            {"hardware_slot": 7},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(
            FingerprintSlot.objects.filter(
                slot_number=7,
                member=self.bob,
                status=FingerprintSlot.Status.OCCUPIED,
            ).exists()
        )

        second = self.client.patch(
            f"/api/members/{self.bob.pk}/",
            {"hardware_slot": 9},
            format="json",
        )
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=7).exists())
        self.assertTrue(FingerprintSlot.objects.filter(slot_number=9).exists())
        self.bob.refresh_from_db()
        self.assertEqual(self.bob.hardware_slot, 9)

    def test_slot_summary_counts_occupied_and_available(self):
        summary = slot_summary()
        self.assertEqual(summary["total"], 127)
        self.assertEqual(summary["occupied"], 1)
        self.assertEqual(summary["available"], 126)
        self.assertEqual(summary["percent_used"], round(100 / 127, 1))
        self.assertEqual(summary["recent"][0]["slot_number"], 1)

    def test_reserve_slot_blocks_second_reservation(self):
        from devices.models import Device, DeviceCommand

        device = Device.objects.create(
            device_id="ESP32-SLOT", location_name="Gate"
        )
        command = DeviceCommand.objects.create(device=device, target_slot=12)
        reserve_slot(12, command)
        row = FingerprintSlot.objects.get(slot_number=12)
        self.assertEqual(row.status, FingerprintSlot.Status.RESERVED)
        self.assertEqual(row.command_id, command.pk)

        second = DeviceCommand.objects.create(device=device, target_slot=12)
        with self.assertRaises(SlotConflict) as ctx:
            reserve_slot(12, second)
        self.assertIn("reserved for an active enrollment command", str(ctx.exception))

        self.assertTrue(
            release_slot(12, command=command, reason="test release")
        )
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=12).exists())

    def test_deleting_member_releases_their_registry_row(self):
        # Use direct model delete; the post_delete signal frees the slot row.
        self.alice.delete()
        self.assertFalse(FingerprintSlot.objects.filter(slot_number=1).exists())
