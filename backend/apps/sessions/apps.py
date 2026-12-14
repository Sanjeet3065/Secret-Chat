from django.apps import AppConfig


class UserSessionsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.sessions"
    # Avoid colliding with django.contrib.sessions' default app label 'sessions'.
    label = "user_sessions"
    verbose_name = "User Sessions Metadata"
