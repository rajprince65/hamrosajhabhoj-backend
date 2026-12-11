from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from menu.models import Category, MenuItem
from orders import services as order_services
from orders.models import OrderStatus
from resturents.models import Restaurant
from room.models import (
    ChargeKind,
    Guest,
    RateMode,
    Room,
    RoomSettings,
    RoomStatus,
    RoomType,
    StayCharge,
    StayOrder,
    StaySegment,
    StayStatus,
)
from room.serializers import CheckInSerializer, StaySerializer
from room.services import (
    RoomServiceError,
    add_room_to_stay,
    check_in,
    check_out,
    create_room_order,
    post_order_to_room,
    preview_folio,
    remove_room_from_stay,
    shift_room,
)


class MultiRoomFamilyBookingTests(TestCase):
    def setUp(self):
        self.restaurant = Restaurant.objects.create(name="Family Hotel", slug="family-hotel")
        RoomSettings.objects.create(restaurant=self.restaurant)
        self.standard = RoomType.objects.create(
            restaurant=self.restaurant,
            name="Standard",
            default_rate_mode=RateMode.DAILY,
            daily_rate=Decimal("1500.00"),
            hourly_rate=Decimal("300.00"),
        )
        self.deluxe = RoomType.objects.create(
            restaurant=self.restaurant,
            name="Deluxe",
            default_rate_mode=RateMode.DAILY,
            daily_rate=Decimal("2500.00"),
            hourly_rate=Decimal("500.00"),
        )
        self.room1 = Room.objects.create(
            restaurant=self.restaurant, room_type=self.standard, room_number="101"
        )
        self.room2 = Room.objects.create(
            restaurant=self.restaurant, room_type=self.deluxe, room_number="102"
        )
        self.room3 = Room.objects.create(
            restaurant=self.restaurant, room_type=self.standard, room_number="103"
        )
        self.room4 = Room.objects.create(
            restaurant=self.restaurant, room_type=self.standard, room_number="104"
        )
        self.guest = Guest.objects.create(
            restaurant=self.restaurant, full_name="Ram Bahadur", phone="9800000001"
        )
        category = Category.objects.create(restaurant=self.restaurant, name="Meals")
        self.momo = MenuItem.objects.create(
            restaurant=self.restaurant, category=category, name="Momo", base_price=Decimal("200.00")
        )
        self.thali = MenuItem.objects.create(
            restaurant=self.restaurant, category=category, name="Thali", base_price=Decimal("350.00")
        )

    def test_multi_room_check_in_and_serializer(self):
        stay = check_in(
            restaurant=self.restaurant,
            room_id=self.room1.id,
            additional_room_ids=[self.room2.id, self.room3.id],
            guest_id=self.guest.id,
            advance_amount=Decimal("1000.00"),
        )
        for room in (self.room1, self.room2, self.room3):
            room.refresh_from_db()
            self.assertEqual(room.status, RoomStatus.OCCUPIED)

        self.room4.refresh_from_db()
        self.assertEqual(self.room4.status, RoomStatus.AVAILABLE)

        self.assertEqual(stay.segments.filter(ended_at__isnull=True).count(), 3)
        data = StaySerializer(stay).data
        self.assertEqual(data["current_room_number"], "101, 102, 103")
        self.assertEqual(data["current_room_numbers"], ["101", "102", "103"])

    def test_check_in_atomic_rollback_if_extra_room_unavailable(self):
        self.room2.status = RoomStatus.MAINTENANCE
        self.room2.save(update_fields=["status"])

        with self.assertRaises(RoomServiceError) as ctx:
            check_in(
                restaurant=self.restaurant,
                room_id=self.room1.id,
                additional_room_ids=[self.room2.id],
                guest_id=self.guest.id,
            )
        self.assertEqual(ctx.exception.code, "room_unavailable")
        self.room1.refresh_from_db()
        self.assertEqual(self.room1.status, RoomStatus.AVAILABLE)
        self.assertEqual(StaySegment.objects.count(), 0)

    def test_checkin_serializer_rejects_duplicate_or_primary_in_extras(self):
        s1 = CheckInSerializer(
            data={
                "room_id": str(self.room1.id),
                "additional_room_ids": [str(self.room1.id)],
                "guest_id": str(self.guest.id),
            }
        )
        self.assertFalse(s1.is_valid())
        self.assertIn("additional_room_ids", s1.errors)

        s2 = CheckInSerializer(
            data={
                "room_id": str(self.room1.id),
                "additional_room_ids": [str(self.room2.id), str(self.room2.id)],
                "guest_id": str(self.guest.id),
            }
        )
        self.assertFalse(s2.is_valid())
        self.assertIn("additional_room_ids", s2.errors)

    def test_add_and_remove_room_during_stay(self):
        stay = check_in(
            restaurant=self.restaurant,
            room_id=self.room1.id,
            guest_id=self.guest.id,
        )
        # Cannot remove last room
        with self.assertRaises(RoomServiceError) as ctx:
            remove_room_from_stay(stay=stay, room_id=self.room1.id)
        self.assertEqual(ctx.exception.code, "last_room")

        # Add room 2
        seg2 = add_room_to_stay(stay=stay, room_id=self.room2.id)
        self.assertEqual(seg2.room_number_snapshot, "102")
        self.room2.refresh_from_db()
        self.assertEqual(self.room2.status, RoomStatus.OCCUPIED)

        # Duplicate add fails
        with self.assertRaises(RoomServiceError) as ctx_dup:
            add_room_to_stay(stay=stay, room_id=self.room2.id)
        self.assertEqual(ctx_dup.exception.code, "room_already_in_stay")

        # Early release room 2 -> dirty + ROOM charge created
        charge = remove_room_from_stay(stay=stay, room_id=self.room2.id)
        self.assertIsNotNone(charge)
        self.assertEqual(charge.kind, ChargeKind.ROOM)
        self.assertEqual(charge.amount, Decimal("2500.00"))
        self.room2.refresh_from_db()
        self.assertEqual(self.room2.status, RoomStatus.DIRTY)
        self.room1.refresh_from_db()
        self.assertEqual(self.room1.status, RoomStatus.OCCUPIED)

    def test_shift_specific_room_in_multi_room_stay(self):
        stay = check_in(
            restaurant=self.restaurant,
            room_id=self.room1.id,
            additional_room_ids=[self.room2.id],
            guest_id=self.guest.id,
        )
        new_seg = shift_room(stay=stay, from_room_id=self.room2.id, new_room_id=self.room4.id)
        self.assertEqual(new_seg.room_number_snapshot, "104")

        self.room1.refresh_from_db()
        self.room2.refresh_from_db()
        self.room4.refresh_from_db()
        self.assertEqual(self.room1.status, RoomStatus.OCCUPIED)
        self.assertEqual(self.room2.status, RoomStatus.DIRTY)
        self.assertEqual(self.room4.status, RoomStatus.OCCUPIED)

    @patch("orders.services._broadcast_order")
    def test_multi_room_orders_and_checkout_settlement(self, _broadcast):
        stay = check_in(
            restaurant=self.restaurant,
            room_id=self.room1.id,
            additional_room_ids=[self.room2.id],
            guest_id=self.guest.id,
            advance_amount=Decimal("1000.00"),
        )

        # Room 102 orders Momo
        order_102 = create_room_order(
            stay=stay,
            room_number="102",
            items_payload=[{"menu_item_id": self.momo.id, "quantity": 2}],
        )
        self.assertEqual(order_102.table_name, "Room 102")

        # Room 102 orders again before posting -> reuses order_102
        order_102_again = create_room_order(
            stay=stay,
            room_number="102",
            items_payload=[{"menu_item_id": self.momo.id, "quantity": 1}],
        )
        self.assertEqual(order_102_again.id, order_102.id)

        # Room 101 orders Thali -> separate order for Room 101
        order_101 = create_room_order(
            stay=stay,
            room_number="101",
            items_payload=[{"menu_item_id": self.thali.id, "quantity": 1}],
        )
        self.assertNotEqual(order_101.id, order_102.id)
        self.assertEqual(order_101.table_name, "Room 101")

        # Unknown room fails
        with self.assertRaises(RoomServiceError) as ctx_bad:
            create_room_order(
                stay=stay,
                room_number="999",
                items_payload=[{"menu_item_id": self.momo.id, "quantity": 1}],
            )
        self.assertEqual(ctx_bad.exception.code, "room_not_in_stay")

        # Checkout blocked while items are pending
        with self.assertRaises(RoomServiceError) as ctx_pend:
            check_out(stay=stay, cash_amount=Decimal("5000.00"))
        self.assertEqual(ctx_pend.exception.code, "items_pending")

        # Mark all items served
        for order in (order_101, order_102):
            for item in order.items.all():
                item.served_quantity = item.quantity
                item.save(update_fields=["served_quantity"])
            order.status = OrderStatus.SERVED
            order.save(update_fields=["status"])

        # Post order_101 manually; leave order_102 to auto-post on checkout
        post_order_to_room(stay=stay, order_id=order_101.id)

        # Folio preview before checkout shows both open rooms + posted food
        folio = preview_folio(stay)
        self.assertEqual(len(folio.open_segments), 2)
        self.assertEqual(folio.room_total, Decimal("4000.00"))  # 1500 + 2500

        # Checkout settles everything into one invoice
        # Room: 1500 + 2500 = 4000; Food: 350 + (3 * 200) = 950; Grand = 4950; Advance = 1000 -> Cash 3950
        invoice = check_out(stay=stay, cash_amount=Decimal("3950.00"))
        self.assertEqual(invoice.room_numbers_snapshot, "101, 102")
        self.assertEqual(invoice.room_total, Decimal("4000.00"))
        self.assertEqual(invoice.food_total, Decimal("950.00"))
        self.assertEqual(invoice.grand_total, Decimal("4950.00"))
        self.assertEqual(invoice.due_amount, Decimal("0.00"))

        stay.refresh_from_db()
        self.assertEqual(stay.status, StayStatus.CHECKED_OUT)
        for room in (self.room1, self.room2):
            room.refresh_from_db()
            self.assertEqual(room.status, RoomStatus.DIRTY)

        # Verify StayOrder records preserved room_number_snapshot
        so_102 = StayOrder.objects.get(stay=stay, order_id=order_102.id)
        self.assertEqual(so_102.room_number_snapshot, "102")
        self.assertTrue(so_102.posted_to_folio)
