from django.apps import AppConfig
from django.contrib.auth.signals import user_logged_in


class TrainingConfig(AppConfig):
    name = "training"

    def ready(self):
        from .analytics import record_login
        user_logged_in.connect(record_login, dispatch_uid="training.analytics.login")
