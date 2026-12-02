"""Keep the per-request NGO status check honest: saving an Ngo clears its
cached status, so a suspension takes effect on its members' next request."""

from django.db.models.signals import post_save
from django.dispatch import receiver

from momcare_platform.core.ngo import access
from momcare_platform.core.ngo.models import Ngo


@receiver(post_save, sender=Ngo)
def _forget_status(sender, instance, **kwargs) -> None:
    access.forget(instance.pk)
