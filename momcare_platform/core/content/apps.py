from django.apps import AppConfig


class ContentConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "momcare_platform.core.content"
    label = "content"
    verbose_name = "Content management (overrides with approval)"

    def ready(self) -> None:
        # The three kinds whose defaults live in core; modules register theirs
        # (tips, weekly content, danger-sign wording) in their own ready().
        from momcare_platform.core.content import core_kinds  # noqa: PLC0415

        core_kinds.register_all()
