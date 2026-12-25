from datetime import date
from urllib.parse import urlencode

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.template.response import TemplateResponse
from django.urls import path, reverse

from activities.utils.seasons import get_season_dates_containing
from .models import ComparisonRate, PassOffer, SeasonPass, TicketPrice
from .price_check import prices_to_check


def season_of(day):
    """'2025/26' for a day, with the default start of a season."""
    start = get_season_dates_containing(day)[0].year
    return f"{start}/{(start + 1) % 100:02d}"


@admin.register(SeasonPass)
class SeasonPassAdmin(admin.ModelAdmin):
    autocomplete_fields = ["skiarea", "skiarea_network"]


@admin.register(TicketPrice)
class TicketPriceAdmin(admin.ModelAdmin):
    """The general prices only: what a user entered as paid is theirs, neither listed nor editable here."""

    fields = ["skiarea", "name", "price", "price_high", "valid_from", "valid_until"]
    autocomplete_fields = ["skiarea"]
    list_display = ["skiarea", "name", "price", "price_high", "valid_from", "valid_until"]
    list_select_related = ["skiarea"]
    search_fields = ["skiarea__name", "name"]
    ordering = ["skiarea__name", "-valid_from"]
    save_as = True

    def get_queryset(self, request):
        return super().get_queryset(request).filter(user=None)

    def get_urls(self):
        check = path("prices-to-check/", self.admin_site.admin_view(self.check_view), name="cost_ticketprice_check")
        return [check, *super().get_urls()]

    def check_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        check = prices_to_check()
        add = reverse("admin:cost_ticketprice_add")
        rows = []
        for row in check.missing:
            filled = {"skiarea": row.area.pk, "valid_from": row.valid_from, "valid_until": row.valid_until}
            rows.append((row, f"{add}?{urlencode(filled)}"))
        context = {
            **self.admin_site.each_context(request),
            "title": "Prices to check",
            "opts": self.model._meta,
            "day": check.day,
            "never": [(row, url) for row, url in rows if row.older is None],
            "older": [(row, url) for row, url in rows if row.older is not None],
        }
        return TemplateResponse(request, "admin/cost/ticketprice/prices_to_check.html", context)


class SeasonFilter(admin.SimpleListFilter):
    title = "season"
    parameter_name = "season"

    def lookups(self, request, model_admin):
        starts = model_admin.get_queryset(request).values_list("valid_from", flat=True)
        years = {get_season_dates_containing(day)[0].year for day in starts}
        return [(str(year), season_of(date(year, 12, 1))) for year in sorted(years, reverse=True)]

    def queryset(self, request, queryset):
        if not (self.value() or "").isdigit() or not 1900 <= int(self.value()) < 9999:
            return queryset
        start, end = get_season_dates_containing(date(int(self.value()), 12, 1))
        return queryset.filter(valid_from__gte=start.date(), valid_from__lte=end.date())


@admin.register(PassOffer)
class PassOfferAdmin(admin.ModelAdmin):
    """Listed pass prices. For the next season, open one and use "Save as new"."""

    fields = [
        "skiarea",
        "skiarea_network",
        "price",
        "valid_from",
        "valid_until",
        "presale_price",
        "presale_until",
        "source_url",
    ]
    autocomplete_fields = ["skiarea", "skiarea_network"]
    list_display = ["season", "target", "price", "presale_price", "presale_until", "valid_from", "valid_until"]
    list_display_links = ["season", "target"]
    list_filter = [SeasonFilter]
    list_select_related = ["skiarea", "skiarea_network"]
    search_fields = ["skiarea__name", "skiarea_network__name"]
    ordering = ["-valid_from", "skiarea_network__name", "skiarea__name"]
    save_as = True

    @admin.display(ordering="valid_from")
    def season(self, offer):
        return season_of(offer.valid_from)

    @admin.display(description="area or network")
    def target(self, offer):
        return offer.skiarea.name if offer.skiarea else offer.skiarea_network.name


@admin.register(ComparisonRate)
class ComparisonRateAdmin(admin.ModelAdmin):
    list_display = ["currency", "valid_from", "chf"]
    list_filter = ["currency"]
    ordering = ["currency", "-valid_from"]
    save_as = True
