from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


def first_farm(apps, schema_editor):
    """Farm #1 is the old single farm (code GT keeps the GT- order numbers); role groups become memberships."""
    Farm = apps.get_model("core", "Farm")
    farm = Farm.objects.order_by("pk").first()
    if farm is None:
        farm = Farm.objects.create(name="GoTani Farm", code="GT")
    for f in Farm.objects.filter(code=""):
        f.code = "GT" if f.pk == farm.pk else f"K{f.pk}"
        f.save(update_fields=["code"])
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    Membership = apps.get_model("core", "Membership")
    order = ["OWNER", "MANAGER", "WORKER", "CASHIER"]
    for user in User.objects.prefetch_related("groups"):
        names = {g.name for g in user.groups.all()}
        role = next((r for r in order if r in names), None)
        if role:
            Membership.objects.get_or_create(user=user, farm=farm, defaults={"role": role})
            user.groups.clear()


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("core", "0007_legal_fixes"),
    ]

    operations = [
        migrations.RenameModel("FarmProfile", "Farm"),
        migrations.RemoveConstraint("farm", "farmprofile_singleton"),
        migrations.AlterModelOptions("farm", {"ordering": ["name"], "verbose_name": "kebun", "verbose_name_plural": "kebun"}),
        migrations.AddField("farm", "code", models.CharField(default="", max_length=6, verbose_name="kode")),
        migrations.AddField("farm", "kind", models.CharField(
            choices=[("COMMERCIAL", "Komersial"), ("RESEARCH", "Riset")], default="COMMERCIAL", max_length=12,
            verbose_name="jenis kebun")),
        migrations.AddField("farm", "is_active", models.BooleanField(default=True, verbose_name="aktif")),
        migrations.AddField("farm", "created_at", models.DateTimeField(default=django.utils.timezone.now, verbose_name="dibuat pada")),
        migrations.CreateModel(
            name="Membership",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("role", models.CharField(max_length=10, verbose_name="peran")),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("farm", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="memberships",
                                           to="core.farm", verbose_name="kebun")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="memberships",
                                           to=settings.AUTH_USER_MODEL, verbose_name="pengguna")),
            ],
            options={"verbose_name": "keanggotaan", "verbose_name_plural": "keanggotaan", "ordering": ["farm__name"],
                     "constraints": [models.UniqueConstraint(fields=("user", "farm"), name="membership_unique_user_farm")]},
        ),
        migrations.AddField("userprofile", "last_farm", models.ForeignKey(
            blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="core.farm")),
        migrations.RunPython(first_farm, migrations.RunPython.noop),
        migrations.AlterField("farm", "code", models.CharField(max_length=6, unique=True, verbose_name="kode")),
    ]
