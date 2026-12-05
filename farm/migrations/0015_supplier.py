from django.db import migrations, models
import django.db.models.deletion
import django.db.models.functions.text


def to_rows(apps, schema_editor):
    """Every distinct free-text supplier/vendor (case-insensitive) becomes one Supplier row."""
    Supplier = apps.get_model("farm", "Supplier")
    InputPurchase = apps.get_model("farm", "InputPurchase")
    Expense = apps.get_model("farm", "Expense")
    by_key = {}

    def row(text):
        name = (text or "").strip()[:150]
        if not name:
            return None
        key = name.lower()
        if key not in by_key:
            by_key[key] = Supplier.objects.create(name=name)
        return by_key[key]

    for p in InputPurchase.objects.exclude(supplier_text=""):
        p.supplier = row(p.supplier_text)
        p.save(update_fields=["supplier"])
    for e in Expense.objects.exclude(vendor_text=""):
        e.vendor = row(e.vendor_text)
        e.save(update_fields=["vendor"])


def to_text(apps, schema_editor):
    InputPurchase = apps.get_model("farm", "InputPurchase")
    Expense = apps.get_model("farm", "Expense")
    for p in InputPurchase.objects.exclude(supplier=None).select_related("supplier"):
        p.supplier_text = p.supplier.name
        p.save(update_fields=["supplier_text"])
    for e in Expense.objects.exclude(vendor=None).select_related("vendor"):
        e.vendor_text = e.vendor.name
        e.save(update_fields=["vendor_text"])


class Migration(migrations.Migration):
    dependencies = [("farm", "0014_planted_unit_label")]

    operations = [
        migrations.CreateModel(
            name="Supplier",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=150, verbose_name="nama")),
                ("phone", models.CharField(blank=True, max_length=30, verbose_name="telepon")),
                ("notes", models.TextField(blank=True, verbose_name="catatan")),
                ("is_active", models.BooleanField(default=True, verbose_name="aktif")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="dibuat pada")),
            ],
            options={"verbose_name": "pemasok", "verbose_name_plural": "pemasok", "ordering": ["name"],
                     "constraints": [models.UniqueConstraint(django.db.models.functions.text.Lower("name"),
                                                             name="uniq_supplier_name_ci")]},
        ),
        migrations.RenameField("inputpurchase", "supplier", "supplier_text"),
        migrations.RenameField("expense", "vendor", "vendor_text"),
        migrations.AddField(
            "inputpurchase", "supplier",
            models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                              related_name="purchases", to="farm.supplier", verbose_name="pemasok"),
        ),
        migrations.AddField(
            "expense", "vendor",
            models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                              related_name="expenses", to="farm.supplier", verbose_name="vendor"),
        ),
        migrations.RunPython(to_rows, to_text),
        migrations.RemoveField("inputpurchase", "supplier_text"),
        migrations.RemoveField("expense", "vendor_text"),
    ]
