from collections import defaultdict
from datetime import date

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.forms.models import BaseInlineFormSet
from django.utils import timezone
from django_countries import countries

from . import network_files, places, topology
from .models import (
    OVERLAPPING_PERIODS,
    Aerialway,
    Node,
    Piste,
    Region,
    SkiArea,
    SkiAreaNetwork,
    SkiAreaNetworkMember,
    Station,
    Way,
)


class MapAdmin(admin.ModelAdmin):
    """Admin edits to what maps draw invalidate the cached area maps, in the transaction of the edit.

    Model signals are not used: they would fire for every way during an import.
    """

    def bump(self):
        topology.bump_map()

    def save_model(self, request, obj, form, change):
        with transaction.atomic():
            super().save_model(request, obj, form, change)
            self.bump()

    def delete_model(self, request, obj):
        with transaction.atomic():
            super().delete_model(request, obj)
            self.bump()

    def delete_queryset(self, request, queryset):
        with transaction.atomic():
            super().delete_queryset(request, queryset)
            self.bump()


class TopologyAdmin(MapAdmin):
    """Stations, aerialways and their ways and nodes are lift topology: edits also invalidate cached lift graphs."""

    def bump(self):
        topology.bump()


@admin.register(Station)
class StationAdmin(TopologyAdmin):
    pass


@admin.register(Aerialway)
class AerialwayAdmin(TopologyAdmin):
    pass


admin.site.register(Node, TopologyAdmin)
admin.site.register(Way, TopologyAdmin)
admin.site.register(Piste, MapAdmin)


class SkiAreaForm(forms.ModelForm):
    """Kosovo has no ISO code, so ``django_countries`` does not know the "XK" the import stores."""

    country = forms.ChoiceField(required=False, choices=[("", "---------"), *countries, ("XK", "Kosovo")])

    def clean_country(self):
        return self.cleaned_data["country"] or None

    def _get_validation_exclusions(self):
        # The model would refuse "XK"
        return super()._get_validation_exclusions() | {"country"}


@admin.register(SkiArea)
class SkiAreaAdmin(MapAdmin):
    search_fields = ["name"]  # also lets other forms find an area by typing instead of loading them all
    ordering = ["name", "pk"]  # the search answers in pages
    # Staff correct country and region and tick "place fixed"; the import fills the rest.
    # way and ways as inputs would each list every way of the map. ways and tags would be required to save, and areas
    # without an outline have neither
    readonly_fields = ["way", "ways", "tags", "lift_count", "counted_since"]
    form = SkiAreaForm

    def save_model(self, request, obj, form, change):
        # An area that staff move to another region or country counts there from now on
        if {"region", "country"} & set(form.changed_data) and obj.counted_since:
            obj.counted_since = timezone.now().date()
        super().save_model(request, obj, form, change)
        # The price of a day depends on the country, and no import recalculates for a fixed place
        if change and "country" in form.changed_data:
            transaction.on_commit(lambda: places.recompute_costs([obj.pk]))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "region":
            # Without the outlines: hundreds of large rows
            kwargs["queryset"] = Region.objects.defer("geom").order_by("code")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class PeriodFormSet(BaseInlineFormSet):
    """Refuses periods that overlap, over all rows of the save: Django skips the model's constraint in an inline."""

    def clean(self):
        super().clean()
        periods = defaultdict(list)  # area -> [(first day, last day)]
        for form in self.forms:
            data = form.cleaned_data
            # A row with a wrong value lacks it here and is reported on its own
            if data.get("DELETE") or not {"member", "valid_from", "valid_to"} <= data.keys() or not data["member"]:
                continue
            first, last = data["valid_from"] or date.min, data["valid_to"] or date.max
            if last < first:
                continue
            if any(first <= other_last and other_first <= last for other_first, other_last in periods[data["member"]]):
                raise ValidationError(f"{data['member']}: {OVERLAPPING_PERIODS}")
            periods[data["member"]].append((first, last))


def _kept(network):
    """The file the network is kept in, or None. Then only its price is changed here."""
    return network_files.file_for(network.name) if network and network.pk else None


class SkiAreaNetworkMemberInline(admin.TabularInline):
    """The areas of a pass. Only changes are entered: an area that stays needs no new row."""

    model = SkiAreaNetworkMember
    formset = PeriodFormSet
    fields = ["member", "valid_from", "valid_to", "max_days", "valid_during"]
    autocomplete_fields = ["member"]
    ordering = ["member__name", "member", F("valid_from").asc(nulls_first=True)]
    extra = 1

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("member", "ski_area_network")

    # ``obj`` is the network
    def has_add_permission(self, request, obj=None):
        return not _kept(obj) and super().has_add_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        return not _kept(obj) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not _kept(obj) and super().has_delete_permission(request, obj)


class NetworkAdminForm(forms.ModelForm):
    def clean_name(self):
        name = self.cleaned_data["name"]
        if refused := network_files.refusal(name):
            raise ValidationError(refused)
        return name


@admin.register(SkiAreaNetwork)
class SkiAreaNetworkAdmin(admin.ModelAdmin):
    search_fields = ["name"]
    form = NetworkAdminForm
    inlines = [SkiAreaNetworkMemberInline]

    def get_readonly_fields(self, request, obj=None):
        return ["name"] if _kept(obj) else []

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if file := _kept(obj):
            fieldsets[0][1]["description"] = f"Name and areas are kept in {file}: change them there."
        return fieldsets

    def has_delete_permission(self, request, obj=None):
        return not _kept(obj) and super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        kept = [network.pk for network in queryset if _kept(network)]
        if kept:
            self.message_user(request, "Networks that are kept in a file were not deleted.", messages.ERROR)
        super().delete_queryset(request, queryset.exclude(pk__in=kept))


class SkiAreaNetworkMemberForm(forms.ModelForm):
    def clean_ski_area_network(self):
        network = self.cleaned_data["ski_area_network"]
        if refused := network_files.refusal(network.name):
            raise ValidationError(refused)
        return network


@admin.register(SkiAreaNetworkMember)
class SkiAreaNetworkMemberAdmin(admin.ModelAdmin):
    form = SkiAreaNetworkMemberForm
    autocomplete_fields = ["ski_area_network", "member"]
    list_select_related = ["ski_area_network", "member"]
    search_fields = ["ski_area_network__name", "member__name"]

    def has_change_permission(self, request, obj=None):
        return not (obj and _kept(obj.ski_area_network)) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj and _kept(obj.ski_area_network)) and super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        kept = [row.pk for row in queryset.select_related("ski_area_network") if _kept(row.ski_area_network)]
        if kept:
            self.message_user(request, "Areas of networks that are kept in a file were not deleted.", messages.ERROR)
        super().delete_queryset(request, queryset.exclude(pk__in=kept))
