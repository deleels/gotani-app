from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("invoicing", "0006_shipping_address")]

    operations = [
        migrations.CreateModel(
            name="PaymentAccount",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("label", models.CharField(help_text="Misalnya: Rekening utama", max_length=60, verbose_name="label")),
                ("provider", models.CharField(max_length=60, verbose_name="bank / penyedia")),
                ("account_number", models.CharField(blank=True, max_length=40, verbose_name="nomor rekening")),
                ("holder", models.CharField(blank=True, max_length=120, verbose_name="atas nama")),
                ("qris", models.ImageField(blank=True, upload_to="qris/", verbose_name="gambar QRIS (opsional)")),
                ("is_active", models.BooleanField(default=True, verbose_name="aktif")),
            ],
            options={"verbose_name": "rekening pembayaran", "verbose_name_plural": "rekening pembayaran",
                     "ordering": ["label", "id"]},
        ),
        migrations.AddField("invoice", "payment_accounts", models.ManyToManyField(
            blank=True, related_name="+", to="invoicing.paymentaccount", verbose_name="pembayaran ke")),
        migrations.AddField("invoice", "payment_accounts_snapshot", models.JSONField(blank=True, default=list)),
    ]
