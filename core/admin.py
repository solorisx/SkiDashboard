from allauth.mfa.admin import AuthenticatorAdmin  # registers Authenticator, likewise
from allauth.mfa.models import Authenticator
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin  # registers User, so this import stands before the unregister below
from django.contrib.auth.models import User

from activities.models import Activity, UploadedFile

from .admin_delete import CountedDeletion
from .models import UserProfile

admin.site.register(UserProfile)


class CountedUserAdmin(CountedDeletion, UserAdmin):
    counted = (("Ski days", Activity, "user"), ("Uploaded files", UploadedFile, "user"))


# "core" stands before "auth" in INSTALLED_APPS
admin.site.unregister(User)
admin.site.register(User, CountedUserAdmin)


class SecondFactorAdmin(AuthenticatorAdmin):
    """Who has one, and deleting it for somebody who lost it. Nobody sees or changes the key here."""

    exclude = ("data",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


admin.site.unregister(Authenticator)
admin.site.register(Authenticator, SecondFactorAdmin)
