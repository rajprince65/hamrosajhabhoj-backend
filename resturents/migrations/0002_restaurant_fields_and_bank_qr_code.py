from django.db import migrations, models
import resturents.models


def populate_restaurant_codes(apps, schema_editor):
    Restaurant = apps.get_model("resturents", "Restaurant")
    for restaurant in Restaurant.objects.filter(code__isnull=True).iterator():
        restaurant.code = f"{restaurant.pk:05d}"
        restaurant.save(update_fields=["code"])


class Migration(migrations.Migration):

    dependencies = [
        ("resturents", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="restaurant",
            name="address",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="restaurant",
            name="code",
            field=models.CharField(blank=True, max_length=20, null=True, unique=True),
        ),
        migrations.AddField(
            model_name="restaurant",
            name="contact_email",
            field=models.EmailField(blank=True, max_length=254),
        ),
        migrations.AddField(
            model_name="restaurant",
            name="contact_phone",
            field=models.CharField(blank=True, max_length=30),
        ),
        migrations.AddField(
            model_name="restaurant",
            name="owner_name",
            field=models.CharField(blank=True, max_length=150),
        ),
        migrations.AddField(
            model_name="restaurant",
            name="printer_width",
            field=models.PositiveSmallIntegerField(
                choices=[
                    (32, "32 (58mm compact printer)"),
                    (40, "40 (70mm printer)"),
                    (42, "42 (80mm standard printer)"),
                    (48, "48 (wide 80mm printer)"),
                    (64, "64 (large format printer)"),
                ],
                default=48,
                help_text="Characters per line used when formatting printed bills/receipts.",
            ),
        ),
        migrations.RunPython(populate_restaurant_codes, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="restaurant",
            name="code",
            field=models.CharField(blank=True, max_length=20, unique=True),
        ),
        migrations.CreateModel(
            name="BankQrCode",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("bank_name", models.CharField(max_length=100)),
                (
                    "qr_image",
                    models.ImageField(
                        blank=True,
                        null=True,
                        upload_to=resturents.models.bank_qr_upload_path,
                    ),
                ),
                (
                    "restaurant",
                    models.ForeignKey(
                        on_delete=models.deletion.CASCADE,
                        related_name="bank_qr_codes",
                        to="resturents.restaurant",
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
    ]