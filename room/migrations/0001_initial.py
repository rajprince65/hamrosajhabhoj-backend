"""
Phase 1: RoomSettings, RoomType, Room, RoomStatusLog, Guest.

Generated manually (makemigrations requires DB access; the migration
content matches exactly what Django would generate).
"""
import uuid
from decimal import Decimal

import django.conf
import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("resturents", "__first__"),
        django.conf.settings.AUTH_USER_MODEL.split(".") and
        # Resolve AUTH_USER_MODEL to its app label & model name for the dependency.
        # Default: ("accounts", "user") — adjust if your AUTH_USER_MODEL differs.
        [("accounts", "0001_initial")][0],
    ]

    operations = [
        # ── RoomSettings ─────────────────────────────────────────────────────
        migrations.CreateModel(
            name="RoomSettings",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("is_enabled", models.BooleanField(default=False)),
                ("hourly_min_hours", models.PositiveSmallIntegerField(default=1)),
                ("hourly_grace_minutes", models.PositiveSmallIntegerField(default=15)),
                ("default_checkout_time", models.TimeField(default="12:00")),
                ("late_checkout_grace_minutes", models.PositiveSmallIntegerField(default=30)),
                ("late_checkout_fee", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=10)),
                ("service_charge_type", models.CharField(default="percent", max_length=10)),
                ("service_charge_value", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=8)),
                ("vat_type", models.CharField(default="percent", max_length=10)),
                ("vat_value", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=8)),
                ("invoice_prefix", models.CharField(blank=True, default="INV", help_text="Prefix for invoice numbers, e.g. 'INV' → INV-001.", max_length=10)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "restaurant",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="room_settings",
                        to="resturents.restaurant",
                    ),
                ),
            ],
            options={"verbose_name": "Room settings", "verbose_name_plural": "Room settings"},
        ),

        # ── RoomType ──────────────────────────────────────────────────────────
        migrations.CreateModel(
            name="RoomType",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=100)),
                ("description", models.TextField(blank=True, default="")),
                ("default_rate_mode", models.CharField(choices=[("hourly", "Hourly"), ("daily", "Daily")], default="daily", max_length=10)),
                ("daily_rate", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=10)),
                ("hourly_rate", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=10)),
                ("max_occupancy", models.PositiveSmallIntegerField(default=2)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "restaurant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="room_types",
                        to="resturents.restaurant",
                    ),
                ),
            ],
            options={"ordering": ["name"]},
        ),
        migrations.AddConstraint(
            model_name="roomtype",
            constraint=models.UniqueConstraint(
                fields=["restaurant", "name"],
                name="unique_room_type_name_per_restaurant",
            ),
        ),

        # ── Room ──────────────────────────────────────────────────────────────
        migrations.CreateModel(
            name="Room",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("room_number", models.CharField(max_length=20)),
                ("description", models.TextField(blank=True, default="")),
                ("status", models.CharField(
                    choices=[
                        ("available", "Available"),
                        ("occupied", "Occupied"),
                        ("dirty", "Dirty / Needs cleaning"),
                        ("maintenance", "Maintenance"),
                    ],
                    default="available",
                    max_length=15,
                )),
                ("daily_rate", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=10)),
                ("hourly_rate", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=10)),
                ("floor_or_wing", models.CharField(
                    blank=True, default="",
                    help_text="Optional grouping label, e.g. '1st Floor', 'East Wing'.",
                    max_length=100,
                )),
                ("max_occupancy", models.PositiveSmallIntegerField(default=2)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "restaurant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="rooms",
                        to="resturents.restaurant",
                    ),
                ),
                (
                    "room_type",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="rooms",
                        to="room.roomtype",
                    ),
                ),
            ],
            options={"ordering": ["room_number"]},
        ),
        migrations.AddConstraint(
            model_name="room",
            constraint=models.UniqueConstraint(
                fields=["restaurant", "room_number"],
                name="unique_room_number_per_restaurant",
            ),
        ),

        # ── RoomStatusLog ─────────────────────────────────────────────────────
        migrations.CreateModel(
            name="RoomStatusLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("from_status", models.CharField(
                    blank=True, default="",
                    choices=[
                        ("available", "Available"),
                        ("occupied", "Occupied"),
                        ("dirty", "Dirty / Needs cleaning"),
                        ("maintenance", "Maintenance"),
                    ],
                    max_length=15,
                )),
                ("to_status", models.CharField(
                    choices=[
                        ("available", "Available"),
                        ("occupied", "Occupied"),
                        ("dirty", "Dirty / Needs cleaning"),
                        ("maintenance", "Maintenance"),
                    ],
                    max_length=15,
                )),
                ("reason", models.CharField(blank=True, default="", max_length=255)),
                ("changed_at", models.DateTimeField(auto_now_add=True)),
                (
                    "changed_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=django.conf.settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "room",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="status_logs",
                        to="room.room",
                    ),
                ),
            ],
            options={"ordering": ["-changed_at"]},
        ),

        # ── Guest ─────────────────────────────────────────────────────────────
        migrations.CreateModel(
            name="Guest",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("full_name", models.CharField(max_length=150)),
                ("phone", models.CharField(blank=True, default="", max_length=30)),
                ("email", models.EmailField(blank=True, default="")),
                ("nationality", models.CharField(blank=True, default="", max_length=100)),
                ("address", models.TextField(blank=True, default="")),
                ("id_type", models.CharField(
                    blank=True, default="",
                    choices=[
                        ("national_id", "National ID"),
                        ("passport", "Passport"),
                        ("driving_lic", "Driving Licence"),
                        ("voter_id", "Voter ID"),
                        ("other", "Other"),
                    ],
                    max_length=15,
                )),
                ("id_number", models.CharField(blank=True, default="", max_length=100)),
                ("customer_id", models.UUIDField(blank=True, db_index=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "restaurant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="room_guests",
                        to="resturents.restaurant",
                    ),
                ),
            ],
            options={"ordering": ["full_name"]},
        ),
    ]
