from django.contrib import admin

from . import topology
from .models import Node, Way, Station, Aerialway, Piste, SkiArea, SkiAreaNetwork, SkiAreaNetworkMember


class TopologyAdmin(admin.ModelAdmin):
    """Admin edits to stations and aerialways change lift topology, so they invalidate cached lift graphs.

    Model signals are not used: they would fire for every way during an import.
    """

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        topology.bump()

    def delete_model(self, request, obj):
        super().delete_model(request, obj)
        topology.bump()

    def delete_queryset(self, request, queryset):
        super().delete_queryset(request, queryset)
        topology.bump()


@admin.register(Station)
class StationAdmin(TopologyAdmin):
    pass


@admin.register(Aerialway)
class AerialwayAdmin(TopologyAdmin):
    pass


admin.site.register(Node)
admin.site.register(Way)
admin.site.register(Piste)
admin.site.register(SkiArea)
admin.site.register(SkiAreaNetwork)
admin.site.register(SkiAreaNetworkMember)
