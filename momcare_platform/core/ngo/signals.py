"""Keep the per-request NGO status check honest: saving an Ngo clears its
cached status, so a suspension takes effect on its members' next request."""

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from momcare_platform.core.ngo import access
from momcare_platform.core.ngo.models import Ngo


@receiver(post_save, sender=Ngo)
def _forget_status(sender, instance, **kwargs) -> None:
    # Now and again after commit: a request between the clear and the commit
    # cached the old row for ORG_STATUS_CACHE_SECONDS (a suspension late by 30 s).
    pk = instance.pk
    access.forget(pk)
    transaction.on_commit(lambda: access.forget(pk))
