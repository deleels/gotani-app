from django.db import migrations, models


def snapshot_issued(apps, schema_editor):
    """Issued and void invoices freeze the buyer's address as it is today."""
    Invoice = apps.get_model("invoicing", "Invoice")
    for inv in Invoice.objects.exclude(status="DRAFT").select_related("buyer"):
        addr = (inv.buyer.address or "").strip()
        inv.billing_address_snapshot = addr
        inv.shipping_address_snapshot = addr
        inv.save(update_fields=["billing_address_snapshot", "shipping_address_snapshot"])


class Migration(migrations.Migration):
    dependencies = [("invoicing", "0005_buyer_withholds_tax")]

    operations = [
        migrations.AddField("buyer", "shipping_address", models.TextField(
            blank=True, help_text="Kosongkan bila barang dikirim ke alamat di atas.", verbose_name="alamat kirim")),
        migrations.AddField("invoice", "ship_to_other", models.BooleanField(default=False, verbose_name="kirim ke alamat lain")),
        migrations.AddField("invoice", "shipping_address", models.TextField(blank=True, verbose_name="alamat kirim")),
        migrations.AddField("invoice", "billing_address_snapshot", models.TextField(blank=True)),
        migrations.AddField("invoice", "shipping_address_snapshot", models.TextField(blank=True)),
        migrations.RunPython(snapshot_issued, migrations.RunPython.noop),
    ]
