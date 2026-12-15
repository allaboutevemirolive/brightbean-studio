from django.apps import AppConfig
from django.db.models.signals import post_migrate


class ComposerConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.composer"
    verbose_name = "Post Composer"

    def ready(self):
        post_migrate.connect(self._register_tasks, sender=self)

    @staticmethod
    def _register_tasks(sender, **kwargs):
        from apps.common.background import register_recurring_task

        from .tasks import purge_trash

        register_recurring_task(purge_trash, repeat=86400, verbose_name="purge_trash")
