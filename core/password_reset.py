"""Where the link to reset a password goes: an account with a confirmed address gets it only there."""

from allauth.account.forms import ResetPasswordForm
from allauth.account.models import EmailAddress


class ConfirmedFirstResetPasswordForm(ResetPasswordForm):
    def clean_email(self):
        email = super().clean_email()
        confirmed = EmailAddress.objects.filter(user__in=self.users, verified=True)
        has_one = set(confirmed.values_list("user_id", flat=True))
        typed = set(confirmed.filter(email__iexact=email).values_list("user_id", flat=True))
        # Without any confirmed address, the typed one is the only way back in. An account dropped here is
        # treated as unknown: same page, same mail
        self.users = [user for user in self.users if user.pk not in has_one or user.pk in typed]
        return email
