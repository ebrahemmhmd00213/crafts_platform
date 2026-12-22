from django.apps import AppConfig





class AccountsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'accounts'

    def ready(self):
        import firebase_admin
        from django.conf import settings
        from firebase_admin import credentials

        path = settings.FIREBASE_CREDENTIALS
        if not path.exists():
            return
        try:
            firebase_admin.get_app()   # مهيّأ بالفعل
        except ValueError:
            firebase_admin.initialize_app(credentials.Certificate(str(path)))