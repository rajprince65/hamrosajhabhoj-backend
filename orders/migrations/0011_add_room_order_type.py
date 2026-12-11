from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0010_backfill_order_item_batches"),
    ]

    operations = [
        migrations.AlterField(
            model_name="order",
            name="order_type",
            field=models.CharField(
                choices=[
                    ("dine_in", "Dine-In"),
                    ("takeaway", "Takeaway"),
                    ("delivery", "Delivery"),
                    ("room", "Room Service"),
                ],
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="orderitem",
            name="order_type",
            field=models.CharField(
                choices=[
                    ("dine_in", "Dine-In"),
                    ("takeaway", "Takeaway"),
                    ("delivery", "Delivery"),
                    ("room", "Room Service"),
                ],
                default="dine_in",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="orderitembatch",
            name="service_type",
            field=models.CharField(
                choices=[
                    ("dine_in", "Dine-In"),
                    ("takeaway", "Takeaway"),
                    ("delivery", "Delivery"),
                    ("room", "Room Service"),
                ],
                max_length=10,
            ),
        ),
    ]
