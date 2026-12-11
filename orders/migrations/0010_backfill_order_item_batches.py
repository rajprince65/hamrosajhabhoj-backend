from django.db import migrations


def backfill_batches(apps, schema_editor):
    OrderItem = apps.get_model("orders", "OrderItem")
    Batch = apps.get_model("orders", "OrderItemBatch")
    database = schema_editor.connection.alias
    for item in OrderItem.objects.using(database).select_related("order").iterator():
        if Batch.objects.using(database).filter(order_item_id=item.pk).exists():
            continue
        Batch.objects.using(database).create(
            order_id=item.order_id,
            order_item_id=item.pk,
            menu_item_id=item.menu_item_id,
            variant_id=item.variant_id,
            service_type=item.order_type,
            # This schema has no OrderItem.created_at; use the order timestamp.
            added_at=item.order.created_at,
            qty=item.quantity,
            served_qty=item.served_quantity,
            cancelled_qty=item.cancelled_quantity,
        )


class Migration(migrations.Migration):
    dependencies = [("orders", "0009_orderitembatch")]
    operations = [migrations.RunPython(backfill_batches, migrations.RunPython.noop)]
