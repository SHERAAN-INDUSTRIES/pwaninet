from django.apps import AppConfig
from pwanimate.version import __version__


class PwanimateConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'pwanimate'
    verbose_name = 'Pwanimate AI & Context'
    version = __version__

    def ready(self):
        # RAG-I03: cache invalidation signal receivers (defensive, lazy).
        import pwanimate.cache.hooks  # noqa: F401
