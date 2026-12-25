from django.urls import path
from . import views
from core.moved import moved
from osm.views import SkiAreaAutocomplete

urlpatterns = [
    path("", moved(views.cost_home), name="cost"),
    path("home/", moved(views.cost_home), name="cost_home"),
    path("season_pass_detail/<int:pass_id>/", moved(views.season_pass_detail), name="season_pass_detail"),
    path("delete_season_pass/<int:pass_id>/", views.delete_season_pass, name="delete_season_pass"),
    path("skiarea-autocomplete/", SkiAreaAutocomplete.as_view(), name="skiarea-autocomplete2"),
    path("home/skiarea-autocomplete/", SkiAreaAutocomplete.as_view(), name="skiarea-autocomplete3"),
]
