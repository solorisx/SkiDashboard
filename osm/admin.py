from django.contrib import admin
from django.db import transaction

from . import topology
from .models import Node, Way, Station, Aerialway, Piste, Region, SkiArea, SkiAreaNetwork, SkiAreaNetworkMember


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


@admin.register(SkiArea)
class SkiAreaAdmin(MapAdmin):
    # Staff correct country and region and tick "place fixed"; the other two come from the import
    readonly_fields = ["lift_count", "counted_since"]

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "region":
            # Without the outlines: hundreds of large rows
            kwargs["queryset"] = Region.objects.defer("geom").order_by("code")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


admin.site.register(SkiAreaNetwork)
admin.site.register(SkiAreaNetworkMember)
