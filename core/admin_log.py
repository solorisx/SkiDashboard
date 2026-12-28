"""Admin log entries about objects that are gone."""

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.db.models import Exists, OuterRef, TextField
from django.db.models.functions import Cast

from core.models import UserProfile
from cost.models import SeasonPass

# Entries of other types stay: they are the record of what staff did
MODELS = (User, UserProfile, EmailAddress, SocialAccount, SeasonPass)


def delete_entries_about_missing_objects():
    """One DELETE per type. ``object_id`` is text and may be anything, so the ids are cast, never ``object_id``."""
    for model in MODELS:
        same_id = model._base_manager.annotate(key=Cast("pk", TextField())).filter(key=OuterRef("object_id"))
        LogEntry.objects.filter(
            ~Exists(same_id),
            content_type=ContentType.objects.get_for_model(model),
            object_id__isnull=False,
        ).delete()
