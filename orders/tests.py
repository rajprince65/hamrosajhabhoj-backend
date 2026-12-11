from unittest.mock import Mock, patch

from datetime import timedelta

from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from redis.exceptions import ConnectionError as RedisConnectionError

from . import services
from .models import Order, OrderItem, OrderItemBatch, OrderStatus, OrderType
from .views import OrderFulfilmentView
from menu.models import Category, MenuItem
from resturents.models import Restaurant


class OrderBroadcastTests(SimpleTestCase):
    @patch("orders.services.async_to_sync")
    @patch("orders.services.get_channel_layer")
    @patch("orders.services.OrderSerializer")
    def test_redis_connection_failure_does_not_escape(
        self, serializer_class, get_channel_layer, async_to_sync
    ):
        order = Mock(pk=42, restaurant_id=7)
        serializer_class.return_value.data = {}
        async_to_sync.return_value.side_effect = RedisConnectionError("Redis is down")

        services._broadcast_order(order, "created")

        async_to_sync.return_value.assert_called_once()


class BatchFulfilmentTests(TestCase):
    def setUp(self):
        self.restaurant = Restaurant.objects.create(name="Batch Test", slug="batch-test")
        category = Category.objects.create(restaurant=self.restaurant, name="Drinks")
        self.item = MenuItem.objects.create(
            restaurant=self.restaurant, category=category, name="Lassi", base_price=100,
        )
        self.order = Order.objects.create(
            restaurant=self.restaurant, order_no=1, order_type=OrderType.TAKEAWAY,
        )
        self.line = OrderItem.objects.create(
            order=self.order, menu_item=self.item, menu_item_name=self.item.name,
            order_type=OrderType.TAKEAWAY, unit_price=100, quantity=3,
        )
        now = timezone.now()
        self.older = OrderItemBatch.objects.create(
            order=self.order, order_item=self.line, menu_item=self.item,
            service_type=OrderType.TAKEAWAY, added_at=now - timedelta(minutes=30), qty=1,
        )
        self.newer = OrderItemBatch.objects.create(
            order=self.order, order_item=self.line, menu_item=self.item,
            service_type=OrderType.TAKEAWAY, added_at=now - timedelta(minutes=10), qty=2,
        )

    @patch("orders.services._broadcast_order")
    def test_fifo_and_order_status(self, _broadcast):
        services.fulfil_item_batches(
            menu_item_id=self.item.pk, variant_id=None,
            entries=[{"order_id": self.order.pk, "service_type": "takeaway", "qty": 1}],
            action="serve", restaurant=self.restaurant,
        )
        self.older.refresh_from_db()
        self.newer.refresh_from_db()
        self.line.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.older.served_qty, 1)
        self.assertEqual(self.newer.served_qty, 0)
        self.assertEqual(self.order.status, OrderStatus.PENDING)
        self.assertEqual(self.line.served_quantity, 1)

        services.fulfil_item_batches(
            menu_item_id=self.item.pk, variant_id=None,
            entries=[{"order_id": self.order.pk, "service_type": "takeaway", "qty": 2}],
            action="serve", restaurant=self.restaurant,
        )
        self.newer.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.newer.served_qty, 2)
        self.assertEqual(self.order.status, OrderStatus.SERVED)

    def test_over_remaining_is_atomic(self):
        with self.assertRaises(services.BatchQuantityError):
            services.fulfil_item_batches(
                menu_item_id=self.item.pk, variant_id=None,
                entries=[{"order_id": self.order.pk, "service_type": "takeaway", "qty": 4}],
                action="serve", restaurant=self.restaurant,
            )
        self.older.refresh_from_db()
        self.newer.refresh_from_db()
        self.assertEqual((self.older.served_qty, self.newer.served_qty), (0, 0))

    @patch("orders.services.inventory_services.check_stock_availability")
    def test_untouched_recent_batch_merges_without_changing_timestamp(self, _stock):
        # Newest batch is 10 minutes old, so this is a new batch. Move its
        # timestamp to the merge window, then verify the existing timestamp
        # is preserved when a top-up is added.
        self.newer.added_at = timezone.now() - timedelta(seconds=20)
        self.newer.save(update_fields=["added_at"])
        original = self.newer.added_at
        services._create_order_item(order=self.order, restaurant=self.restaurant, row={
            "menu_item_id": self.item.pk, "variant_id": None, "order_type": "takeaway",
            "quantity": 1, "addon_ids": [], "note": "",
        })
        self.newer.refresh_from_db()
        self.assertEqual(self.newer.qty, 3)
        self.assertEqual(self.newer.added_at, original)

    @patch("orders.services.inventory_services.check_stock_availability")
    def test_old_or_touched_newest_batch_starts_a_fresh_batch(self, _stock):
        for served in (0, 1):
            newest = OrderItemBatch.objects.filter(order=self.order).order_by("-added_at", "-id").first()
            newest.added_at = timezone.now() - timedelta(seconds=61) if served == 0 else timezone.now()
            newest.served_qty = served
            newest.save(update_fields=["added_at", "served_qty"])
            before = OrderItemBatch.objects.filter(order=self.order).count()
            services._create_order_item(order=self.order, restaurant=self.restaurant, row={
                "menu_item_id": self.item.pk, "variant_id": None, "order_type": "takeaway",
                "quantity": 1, "addon_ids": [], "note": "",
            })
            self.assertEqual(OrderItemBatch.objects.filter(order=self.order).count(), before + 1)

    def test_foreign_restaurant_order_cannot_be_fulfilled(self):
        other_restaurant = Restaurant.objects.create(name="Other Batch Test", slug="other-batch-test")
        other_order = Order.objects.create(
            restaurant=other_restaurant, order_no=1, order_type=OrderType.TAKEAWAY,
        )
        other_line = OrderItem.objects.create(
            order=other_order, menu_item=self.item, menu_item_name=self.item.name,
            order_type=OrderType.TAKEAWAY, unit_price=100, quantity=1,
        )
        batch = OrderItemBatch.objects.create(
            order=other_order, order_item=other_line, menu_item=self.item,
            service_type=OrderType.TAKEAWAY, added_at=timezone.now(), qty=1,
        )
        with self.assertRaises(services.BatchQuantityError):
            services.fulfil_item_batches(
                menu_item_id=self.item.pk, variant_id=None,
                entries=[{"order_id": other_order.pk, "service_type": "takeaway", "qty": 1}],
                action="serve", restaurant=self.restaurant,
            )
        batch.refresh_from_db()
        self.assertEqual(batch.served_qty, 0)

    def test_payload_groups_by_order_id_and_service_type(self):
        OrderItemBatch.objects.create(
            order=self.order, order_item=self.line, menu_item=self.item,
            service_type=OrderType.DINE_IN, added_at=timezone.now(), qty=1,
        )
        payload = OrderFulfilmentView()._payload(self.item, None, self.restaurant)
        self.assertEqual({row["row_key"] for row in payload["orders"]}, {
            f"{self.order.pk}:takeaway", f"{self.order.pk}:dine_in",
        })

    @patch("orders.services.inventory_services.check_stock_availability")
    def test_add_items_can_enable_delivery_and_save_its_details(self, _stock):
        updated = services.add_items_to_order(
            order=self.order,
            items_payload=[{
                "menu_item_id": self.item.pk, "variant_id": None,
                "order_type": OrderType.DELIVERY, "quantity": 1,
                "addon_ids": [], "note": "",
            }],
            customer_name="Sam",
            customer_phone="9812345678",
            delivery_address_line1="Biratnagar Main Road",
        )
        updated.refresh_from_db()
        self.assertEqual(updated.delivery_address_line1, "Biratnagar Main Road")
        self.assertEqual(updated.customer_name, "Sam")
        self.assertEqual(updated.items.order_by("-id").first().order_type, OrderType.DELIVERY)
        self.assertTrue(updated.items.order_by("-id").first().batches.exists())
