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
