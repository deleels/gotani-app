from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = _("Inti (profil kebun & staf)")

    def ready(self):
        from django.contrib.auth import get_user_model
        from django.db.models.signals import post_delete, post_migrate, post_save, pre_save

        from .models import Farm
        from .services import clear_flag_on_own_password
        from .tenancy import forget_default_farm

        post_save.connect(forget_default_farm, sender=Farm, dispatch_uid="farm-default-save")
        post_delete.connect(forget_default_farm, sender=Farm, dispatch_uid="farm-default-delete")
        # flush (TransactionTestCase teardown) empties core_farm without delete signals
        post_migrate.connect(forget_default_farm, dispatch_uid="farm-default-migrate")
        pre_save.connect(clear_flag_on_own_password, sender=get_user_model(), dispatch_uid="password-flag-clear")
