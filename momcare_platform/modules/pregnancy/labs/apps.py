from django.apps import AppConfig


class LabsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.modules.pregnancy.labs"
    label = "labs"
    verbose_name = "Lab reviews and results"

    def ready(self):
        from momcare_platform.core.media.signals import extraction_finished
        from momcare_platform.modules.pregnancy.labs.checks import on_extraction_finished

        # The OCR worker finished a lab report: check it before anyone reviews it.
        extraction_finished.connect(on_extraction_finished, dispatch_uid="labs.on_extraction_finished")
