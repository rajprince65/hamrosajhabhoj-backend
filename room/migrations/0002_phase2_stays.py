"""
Phase 2: ExtraService, Stay, StaySegment, StayCharge, StayPayment.
"""
import uuid
from decimal import Decimal

import django.conf
import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):

    dependencies = [
        ("room", "0001_initial"),
        ("resturents", "__first__"),
        ("accounts", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="ExtraService",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("name", models.CharField(max_length=150)),
                ("default_price", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=10)),
                ("description", models.CharField(blank=True, default="", max_length=255)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "restaurant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="room_extra_services",
                        to="resturents.restaurant",
                    ),
                ),
            ],
            options={"ordering": ["name"]},
        ),
        migrations.AddConstraint(
            model_name="extraservice",
            constraint=models.UniqueConstraint(
                fields=["restaurant", "name"],
                name="unique_extra_service_name_per_restaurant",
            ),
        ),
        migrations.CreateModel(
            name="Stay",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("status", models.CharField(
                    choices=[("active", "Active"), ("checked_out", "Checked Out"), ("cancelled", "Cancelled")],
                    default="active",
                    max_length=15,
                )),
                ("rate_mode", models.CharField(
                    choices=[("hourly", "Hourly"), ("daily", "Daily")],
                    default="daily",
                    max_length=10,
                )),
                ("check_in_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("expected_check_out_at", models.DateTimeField(blank=True, null=True)),
                ("check_out_at", models.DateTimeField(blank=True, null=True)),
                ("notes", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "guest",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="stays",
                        to="room.guest",
                    ),
                ),
                (
                    "restaurant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="stays",
                        to="resturents.restaurant",
                    ),
                ),
                (
                    "taken_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=django.conf.settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"ordering": ["-check_in_at"]},
        ),
        migrations.CreateModel(
            name="StaySegment",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("room_number_snapshot", models.CharField(max_length=20)),
                ("rate_mode_snapshot", models.CharField(
                    choices=[("hourly", "Hourly"), ("daily", "Daily")],
                    default="daily",
                    max_length=10,
                )),
                ("rate_snapshot", models.DecimalField(decimal_places=2, max_digits=10)),
                ("daily_cap_snapshot", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=10)),
                ("started_at", models.DateTimeField()),
                ("ended_at", models.DateTimeField(blank=True, null=True)),
                (
                    "room",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="stay_segments",
                        to="room.room",
                    ),
                ),
                (
                    "stay",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="segments",
                        to="room.stay",
                    ),
                ),
            ],
            options={"ordering": ["started_at"]},
        ),
        migrations.AddConstraint(
            model_name="staysegment",
            constraint=models.UniqueConstraint(
                condition=Q(ended_at__isnull=True),
                fields=("room",),
                name="unique_open_segment_per_room",
            ),
        ),
        migrations.CreateModel(
            name="StayCharge",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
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
                ("order_id", models.UUIDField(blank=True, db_index=True, null=True)),
                ("voided", models.BooleanField(default=False)),
                ("void_reason", models.CharField(blank=True, default="", max_length=255)),
                ("voided_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=django.conf.settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "extra_service",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="room.extraservice",
                    ),
                ),
                (
                    "stay",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="charges",
                        to="room.stay",
                    ),
                ),
                (
                    "voided_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=django.conf.settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"ordering": ["created_at"]},
        ),
        migrations.CreateModel(
            name="StayPayment",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("amount", models.DecimalField(decimal_places=2, max_digits=12)),
                ("method", models.CharField(
                    choices=[("cash", "Cash"), ("digital", "Digital / QR")],
                    default="cash",
                    max_length=15,
                )),
                ("digital_provider", models.CharField(blank=True, default="", max_length=50)),
                ("reference", models.CharField(blank=True, default="", max_length=100)),
                ("note", models.CharField(blank=True, default="", max_length=255)),
                ("recorded_at", models.DateTimeField(auto_now_add=True)),
                (
                    "recorded_by",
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
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="payments",
                        to="room.stay",
                    ),
                ),
            ],
            options={"ordering": ["recorded_at"]},
        ),
    ]
