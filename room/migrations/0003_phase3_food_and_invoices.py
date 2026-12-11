"""
Phase 3: StayOrder, InvoiceCounter, StayInvoice, StayInvoiceLine.
"""
import uuid
from decimal import Decimal

import django.conf
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("room", "0002_phase2_stays"),
        ("resturents", "__first__"),
        ("accounts", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="StayOrder",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("order_id", models.UUIDField(db_index=True)),
                ("order_no_snapshot", models.PositiveIntegerField()),
                ("posted_to_folio", models.BooleanField(default=False)),
                ("posted_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "stay",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="stay_orders",
                        to="room.stay",
                    ),
                ),
            ],
            options={"ordering": ["created_at"]},
        ),
        migrations.AddConstraint(
            model_name="stayorder",
            constraint=models.UniqueConstraint(
                fields=("stay", "order_id"),
                name="unique_order_per_stay",
            ),
        ),
        migrations.CreateModel(
            name="InvoiceCounter",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("last_value", models.PositiveIntegerField(default=0)),
                (
                    "restaurant",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="room_invoice_counter",
                        to="resturents.restaurant",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="StayInvoice",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("invoice_no", models.PositiveIntegerField()),
                ("invoice_code", models.CharField(max_length=40)),
                ("guest_name_snapshot", models.CharField(max_length=150)),
                ("guest_phone_snapshot", models.CharField(blank=True, default="", max_length=30)),
                ("room_numbers_snapshot", models.CharField(blank=True, default="", max_length=255)),
                ("check_in_at", models.DateTimeField()),
                ("check_out_at", models.DateTimeField()),
                ("room_total", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("food_total", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("extra_total", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("adjustment_total", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("subtotal", models.DecimalField(decimal_places=2, max_digits=12)),
                ("discount_type", models.CharField(default="amount", max_length=10)),
                ("discount_value", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("discount_amount", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("service_charge_type", models.CharField(default="percent", max_length=10)),
                ("service_charge_value", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("service_charge_amount", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("vat_type", models.CharField(default="percent", max_length=10)),
                ("vat_value", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("vat_amount", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("grand_total", models.DecimalField(decimal_places=2, max_digits=12)),
                ("advance_paid", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("tip_amount", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("cash_amount", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("digital_amount", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("digital_provider", models.CharField(blank=True, default="", max_length=50)),
                ("change_returned", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("due_amount", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12)),
                ("customer_id", models.UUIDField(blank=True, db_index=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "restaurant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="room_invoices",
                        to="resturents.restaurant",
                    ),
                ),
                (
                    "settled_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=django.conf.settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "stay",
                    models.OneToOneField(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="invoice",
                        to="room.stay",
                    ),
                ),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.AddConstraint(
            model_name="stayinvoice",
            constraint=models.UniqueConstraint(
                fields=("restaurant", "invoice_no"),
                name="unique_room_invoice_no_per_restaurant",
            ),
        ),
        migrations.CreateModel(
            name="StayInvoiceLine",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(
                    choices=[
                        ("room", "Room Charge"),
                        ("food", "Food & Beverage"),
                        ("extra", "Extra Service"),
                        ("adjustment", "Adjustment"),
                    ],
                    max_length=15,
                )),
                ("description", models.CharField(max_length=255)),
                ("quantity", models.DecimalField(decimal_places=2, default=Decimal("1.00"), max_digits=10)),
                ("unit_price", models.DecimalField(decimal_places=2, max_digits=12)),
                ("amount", models.DecimalField(decimal_places=2, max_digits=12)),
                (
                    "invoice",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="lines",
                        to="room.stayinvoice",
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
    ]
