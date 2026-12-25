from django.db import models
from django.db.models import F, Q
from djmoney.models.fields import MoneyField
from djmoney.settings import CURRENCY_CHOICES
from osm.models import SkiArea, SkiAreaNetwork
from django.contrib.auth.models import User
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db.models import prefetch_related_objects
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from typing import NamedTuple
from activities.models import Activity
from activities.utils.seasons import local_date, user_today


class TicketPrice(models.Model):
    skiarea = models.ForeignKey(SkiArea, on_delete=models.CASCADE)
    name = models.CharField(max_length=255, null=True, blank=True)
    price = MoneyField(max_digits=14, decimal_places=2, default_currency="CHF")
    # The highest price where the area changes it from day to day, in the currency of ``price``, which is then
    # the lowest. Empty: a fixed price. Only for general prices: what a user paid is exact
    price_high = models.DecimalField("highest price", max_digits=14, decimal_places=2, null=True, blank=True)
    valid_from = models.DateField()
    valid_until = models.DateField()
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        # Two constraints: a form leaves out one that names a field it doesn't show, such as the user
        constraints = [
            models.CheckConstraint(
                condition=Q(price_high__isnull=True) | Q(price_high__gte=F("price")),
                name="cost_ticket_price_high_not_below",
                violation_error_message="The highest price must not be below the price.",
            ),
            models.CheckConstraint(
                condition=Q(price_high__isnull=True) | Q(user__isnull=True),
                name="cost_ticket_price_high_general_only",
                violation_error_message="Only a general price can have a highest price.",
            ),
        ]

    def __str__(self):
        return f"{self.name} - {self.price} - {self.skiarea}"

    def is_valid(self, date):
        return self.valid_from <= date <= self.valid_until

    def clean(self):
        # Django also calls clean() when a field failed validation; the field error is reported then.
        if self.valid_from is None or self.valid_until is None or self.price is None:
            return super().clean()
        if self.valid_from > self.valid_until:
            raise ValidationError("valid_from must be before valid_until")
        if self.price.amount < 0:
            raise ValidationError("price must be positive")
        if (
            TicketPrice.objects.filter(
                skiarea_id=self.skiarea_id,
                user_id=self.user_id,
                valid_from__lte=self.valid_until,
                valid_until__gte=self.valid_from,
            )
            .exclude(pk=self.pk)
            .exists()
        ):
            raise ValidationError("A price for this ski area, type and date range already exists")
        super().clean()


class PassOffer(models.Model):
    """What a pass is sold for in one season: the adult list price. ``SeasonPass`` is what a user paid."""

    skiarea = models.ForeignKey(SkiArea, on_delete=models.CASCADE, related_name="pass_offers", null=True, blank=True)
    skiarea_network = models.ForeignKey(
        SkiAreaNetwork, on_delete=models.CASCADE, related_name="pass_offers", null=True, blank=True
    )
    price = MoneyField(max_digits=14, decimal_places=2, default_currency="CHF")
    valid_from = models.DateField()
    valid_until = models.DateField()
    presale_price = models.DecimalField(
        "pre-sale price", max_digits=14, decimal_places=2, null=True, blank=True, help_text="In the price's currency."
    )
    presale_until = models.DateField("pre-sale until", null=True, blank=True)
    source_url = models.URLField("source", max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(skiarea__isnull=True, skiarea_network__isnull=False)
                | Q(skiarea__isnull=False, skiarea_network__isnull=True),
                name="cost_offer_one_target",
                violation_error_message="Choose either a ski area or a ski area network.",
            ),
            models.CheckConstraint(
                condition=Q(valid_until__gte=F("valid_from")),
                name="cost_offer_dates_in_order",
                violation_error_message="Valid until must not be before valid from.",
            ),
            models.CheckConstraint(
                condition=Q(price__gte=0),
                name="cost_offer_price_not_negative",
                violation_error_message="The price must not be negative.",
            ),
            models.CheckConstraint(
                condition=Q(presale_price__isnull=True) | Q(presale_price__gte=0),
                name="cost_offer_presale_not_negative",
                violation_error_message="The pre-sale price must not be negative.",
            ),
            models.CheckConstraint(
                condition=Q(presale_price__isnull=True, presale_until__isnull=True)
                | Q(presale_price__isnull=False, presale_until__isnull=False),
                name="cost_offer_presale_complete",
                violation_error_message="Fill in both the pre-sale price and its last day, or neither.",
            ),
            models.CheckConstraint(
                condition=Q(presale_price__isnull=True) | Q(presale_price__lte=F("price")),
                name="cost_offer_presale_not_above",
                violation_error_message="The pre-sale price must not be above the price.",
            ),
            models.UniqueConstraint(
                fields=["skiarea", "valid_from"],
                name="cost_offer_one_per_area_and_start",
                violation_error_message="This ski area already has an offer from this day.",
            ),
            models.UniqueConstraint(
                fields=["skiarea_network", "valid_from"],
                name="cost_offer_one_per_network_and_start",
                violation_error_message="This network already has an offer from this day.",
            ),
        ]

    def __str__(self):
        return f"{self.skiarea or self.skiarea_network} - {self.price} - {self.valid_from} - {self.valid_until}"

    def clean(self):
        super().clean()
        if (self.skiarea_id is None) == (self.skiarea_network_id is None):
            return
        others = PassOffer.objects.filter(
            skiarea_id=self.skiarea_id, skiarea_network_id=self.skiarea_network_id
        ).exclude(pk=self.pk)
        errors = {}
        # Overlapping dates are refused here only; the database refuses the same start
        if self.valid_from and self.valid_until:
            if others.filter(valid_from__lte=self.valid_until, valid_until__gte=self.valid_from).exists():
                errors[NON_FIELD_ERRORS] = "Another offer for this ski area or network covers some of these days."
        # "Save as new" keeps the old day unless it is changed
        if self.presale_until and others.filter(presale_until=self.presale_until).exists():
            errors["presale_until"] = (
                "Another offer for this ski area or network already has this pre-sale day. "
                "Enter the one of this offer, or clear the pre-sale price and day."
            )
        if errors:
            raise ValidationError(errors)


class ComparisonRate(models.Model):
    """What one unit of a currency is worth in CHF, from a day on. Only to compare listed offers."""

    currency = models.CharField(max_length=3, choices=CURRENCY_CHOICES)
    valid_from = models.DateField()
    chf = models.DecimalField("value in CHF", max_digits=14, decimal_places=6, help_text="Value of one unit.")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(chf__gt=0),
                name="cost_rate_positive",
                violation_error_message="The value must be more than 0.",
            ),
            models.CheckConstraint(
                condition=~Q(currency="CHF"),
                name="cost_rate_not_chf",
                violation_error_message="CHF needs no rate.",
            ),
            models.UniqueConstraint(
                fields=["currency", "valid_from"],
                name="cost_rate_one_per_currency_and_start",
                violation_error_message="This currency already has a rate from this day.",
            ),
        ]

    def __str__(self):
        return f"{self.currency} {self.chf} from {self.valid_from}"


class PassUsage(NamedTuple):
    """What a pass was used for, from one read of its covered activities."""

    activities: list  # within the window
    all_days: set  # local dates with a covered activity, over the whole pass
    cost_per_day: object  # price per day in all_days (Money), or None without one


class SeasonPass(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    skiarea = models.ForeignKey(SkiArea, on_delete=models.CASCADE, related_name="season_passes", null=True, blank=True)
    skiarea_network = models.ForeignKey(
        SkiAreaNetwork, on_delete=models.CASCADE, related_name="season_passes_network", null=True, blank=True
    )
    valid_from = models.DateField()
    valid_until = models.DateField()
    price = MoneyField(max_digits=14, decimal_places=2, default_currency="CHF")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def is_active(self):
        today = user_today(self.user)
        return self.valid_from <= today <= self.valid_until

    def covers(self, activity):
        """Whether this pass covers ``activity``; dates are the activity's local dates, both ends included."""
        if activity.user_id != self.user_id or activity.ski_area_id is None:
            return False
        return self.covers_day(activity.ski_area_id, local_date(activity))

    def covers_day(self, ski_area_id, day):
        """Whether this pass is valid at the ski area on the local date ``day``."""
        if ski_area_id is None or not self.valid_from <= day <= self.valid_until:
            return False
        if self.skiarea_id is not None:
            return ski_area_id == self.skiarea_id
        if self.skiarea_network_id is None:
            return False
        return self.member_on(ski_area_id, day) is not None

    def member_on(self, ski_area_id, day):
        """The ski area's period in the pass's network that holds ``day``, or None.

        The dates apply to the day itself; an empty date means open-ended.
        """
        if self.skiarea_network_id is None:
            return None
        return next(
            (
                member
                for member in self.skiarea_network.members.all()
                if member.member_id == ski_area_id
                and (member.valid_from is None or member.valid_from <= day)
                and (member.valid_to is None or day <= member.valid_to)
            ),
            None,
        )

    def _covered(self, date_from=None, date_until=None):
        """Covered activities within the optional local date window, as a list of lean instances."""
        start = max(self.valid_from, _as_date(date_from) or self.valid_from)
        end = min(self.valid_until, _as_date(date_until) or self.valid_until)
        if start > end:
            return []

        if self.skiarea_id is not None:
            area_ids = [self.skiarea_id]
        elif self.skiarea_network_id is not None:
            prefetch_related_objects([self], "skiarea_network__members")
            area_ids = [member.member_id for member in self.skiarea_network.members.all()]
        else:
            area_ids = []

        # A local date is at most one day off the UTC date, so prefilter with a day of padding and let
        # covers() decide. No time zone conversion in SQL: the database's tzdata may differ from Python's.
        padding = timedelta(days=1)
        first = datetime.combine(max(start, date.min + padding) - padding, time.min, tzinfo=dt_timezone.utc)
        last = datetime.combine(min(end, date.max - padding) + padding, time.max, tzinfo=dt_timezone.utc)
        candidates = (
            Activity.objects.filter(
                user_id=self.user_id, ski_area_id__in=area_ids, start_time__gte=first, start_time__lte=last
            )
            .select_related("user__userprofile")
            .only("user", "ski_area", "start_time", "timezone", "user__userprofile__timezone")
        )
        return [a for a in candidates if start <= local_date(a) <= end and self.covers(a)]

    def covered_activities(self, date_from=None, date_until=None):
        """Activities this pass covers, optionally limited to a local date window (both ends included)."""
        return Activity.objects.filter(pk__in=[a.pk for a in self._covered(date_from, date_until)])

    def covered_days(self, date_from=None, date_until=None):
        """Number of distinct local dates with a covered activity."""
        return len(self.covered_dates(date_from, date_until))

    def covered_dates(self, date_from=None, date_until=None):
        """The distinct local dates with a covered activity, within the optional window (both ends included)."""
        return {local_date(a) for a in self._covered(date_from, date_until)}

    def usage(self, date_from=None, date_until=None):
        """Reads the covered activities once, for pages that show several figures about a pass.

        Only ``activities`` is limited to the window: ``all_days`` and ``cost_per_day`` cover the whole pass, so
        they match the pass detail page also when the window holds only part of the pass.
        """
        start, end = _as_date(date_from) or date.min, _as_date(date_until) or date.max
        dated = [(local_date(a), a) for a in self._covered()]
        all_days = {day for day, _ in dated}
        return PassUsage(
            activities=[a for day, a in dated if start <= day <= end],
            all_days=all_days,
            cost_per_day=self._price_per_day(len(all_days)),
        )

    def get_valid_areas(self):
        """
        Returns a comma-separated string representation of the ski area or ski area network this season pass is valid for.
        """
        if self.skiarea_network:
            return self.skiarea_network.list_members(self.valid_from, self.valid_until)
        elif self.skiarea:
            return self.skiarea.name
        else:
            return "None"

    @property
    def cost_per_day(self):
        return self._price_per_day(self.covered_days())

    def _price_per_day(self, days):
        if days > 0:
            return round(self.price / days, 2)
        return None

    def __str__(self):
        return f"{self.user} - {self.skiarea}{self.skiarea_network} - {self.valid_from} - {self.valid_until}"

    def name(self):
        if self.skiarea:
            return f"Season Pass {self.skiarea.name} ({self.valid_from} to {self.valid_until})"
        elif self.skiarea_network:
            return f"Season Pass {self.skiarea_network.name} ({self.valid_from} to {self.valid_until})"
        else:
            return f"Season Pass (No Ski Area) ({self.valid_from} to {self.valid_until})"

    def clean(self):
        # Django also calls clean() when a field failed validation, so any value may be missing here.
        errors = {}
        if (self.skiarea_id is None) == (self.skiarea_network_id is None):
            message = "Choose either a ski area or a ski area network."
            errors["skiarea"] = errors["skiarea_network"] = message
        if self.valid_from and self.valid_until and self.valid_from > self.valid_until:
            errors["valid_until"] = "Valid until must not be before valid from."
        if self.price is not None and self.price.amount < 0:
            errors["price"] = "The price must not be negative."
        if errors:
            raise ValidationError(errors)
        super().clean()


def user_season_passes(user):
    """The user's passes with everything ``covers`` needs already loaded."""
    return list(SeasonPass.objects.filter(user=user).prefetch_related("skiarea_network__members").order_by("pk"))


def mark_season_pass(activities, user):
    """Set ``has_season_pass`` on each of the activities, loading the user's passes once."""
    passes = user_season_passes(user)
    for activity in activities:
        if passes and activity.user_id == user.pk:
            activity.user = user  # reuse the loaded profile for the time zone fallback
        activity.has_season_pass = any(season_pass.covers(activity) for season_pass in passes)


def _as_date(value):
    return value.date() if isinstance(value, datetime) else value
