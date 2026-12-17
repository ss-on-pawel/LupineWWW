from django.apps import AppConfig


class AssetsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "assets"

    def ready(self):
        # Client deployments have their own settings files. Install the common
        # policy without replacing any client's configuration or secrets.
        from django.conf import settings
        middleware = list(settings.MIDDLEWARE)
        policy = "assets.change_queue.ChangeQueueMiddleware"
        if policy not in middleware:
            index = middleware.index("django.contrib.messages.middleware.MessageMiddleware") + 1
            middleware.insert(index, policy)
            settings.MIDDLEWARE = middleware
