"""Gate, registration rules and per-user scope for every /api/v1/ operation."""

import inspect
import re
from functools import cache, wraps

from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import User
from django.db.models.sql import Query
from django.http import Http404, HttpResponseBase
from django.middleware.gzip import re_accepts_gzip
from django.urls import re_path
from ninja import NinjaAPI, Router
from ninja.constants import NOT_SET
from ninja.errors import ConfigError
from ninja.security import SessionAuth
from ninja.utils import check_csrf

from activities.models import (
    Activity,
    ActivityBadge,
    ActivityPisteSegment,
    IgnoredSource,
    Lap,
    LiftRide,
    PisteRide,
    PolarConnection,
    Trip,
    UploadedFile,
)
from activities.utils.seasons import get_season_bounds
from core.new_client import client_enabled_for
from core.premium import filter_seasons_for_user, is_valid_season_label
from cost.models import ComparisonRate, PassOffer, SeasonPass, TicketPrice
from osm.models import Aerialway, Piste, PisteSegment, SkiArea, SkiAreaNetwork

from .errors import ApiError, ErrorOut, error_response, install_handlers, is_api_error

# model -> lookup path to the owning user
OWNERS = {
    Activity: "user",
    Trip: "user",
    SeasonPass: "user",
    UploadedFile: "user",
    IgnoredSource: "user",
    PolarConnection: "user",
    Lap: "activity__user",
    ActivityBadge: "activity__user",
    ActivityPisteSegment: "activity__user",
    TicketPrice: "user",  # general prices have none
    LiftRide: "lap__activity__user",
    PisteRide: "lap__activity__user",
}
SHARED_MODELS = frozenset({SkiArea, SkiAreaNetwork, Aerialway, Piste, PisteSegment, PassOffer, ComparisonRate})
DOCUMENTED_ERRORS = (400, 401, 403, 404, 422, 429, 500)


def accepts_gzip(request):
    """Whether to send a stored body compressed, as Django's GZipMiddleware decides. It only picks the encoding,
    never the data."""
    return bool(re_accepts_gzip.search(request.headers.get("accept-encoding", "")))


def user_agent(request):
    """The browser's name of itself, for a mail to the owner: printable ASCII, at most 300 characters."""
    return re.sub(r"[^ -~]", "", request.headers.get("user-agent", ""))[:300]


def _user_chains(model, seen=frozenset()):
    """Field names leading from ``model`` to the user table through its own foreign keys."""
    if model is User:
        yield []
        return
    for field in model._meta.concrete_fields:
        if field.is_relation and field.related_model not in seen | {model}:
            for tail in _user_chains(field.related_model, seen | {model}):
                yield [field.name, *tail]


@cache
def per_user_paths():
    """{model: lookups to the owning user} for every model whose rows belong to a user, OWNERS or not."""
    paths = {User: ["pk"]}
    for model in apps.get_models(include_auto_created=True):
        chains = ["__".join(chain) for chain in _user_chains(model)] if model is not User else []
        if chains:
            paths[model] = chains
    return paths


class _ScopedQuery(Query):
    """Refuses a lookup that steps from a model without an owner into rows that belong to users.

    Such a step (``shared(SkiArea).annotate(Count("activity"))``) would reach every user's rows.
    """

    def setup_joins(self, names, opts, alias, can_reuse=None, allow_many=True):
        info = super().setup_joins(names, opts, alias, can_reuse=can_reuse, allow_many=allow_many)
        owned = per_user_paths()
        for step in info.path:
            source, target = step.from_opts.concrete_model, step.to_opts.concrete_model
            if target is not User and target in owned and source not in owned:
                raise ConfigError(f"Lookup from {source.__name__} to {target.__name__} leaves the user's scope")
        return info


def _guarded(queryset):
    queryset.query = queryset.query.chain(_ScopedQuery)
    return queryset


class Scope:
    """The only way endpoints reach the database. The user is None in shared operations."""

    def __init__(self, user):
        self._user = user

    def mine(self, model):
        """The user's own rows of ``model``."""
        if self._user is None:
            raise ConfigError("Shared operations cannot read user data")
        if model not in OWNERS:
            raise ConfigError(f"{model.__name__} has no entry in OWNERS")
        return _guarded(model._default_manager.all()).filter(**{OWNERS[model]: self._user})

    def shared(self, model):
        """All rows of a model that is the same for every user."""
        if model not in SHARED_MODELS:
            raise ConfigError(f"{model.__name__} is not in SHARED_MODELS")
        return _guarded(model._default_manager.all())

    def get(self, model, **lookup):
        """One object, or 404. A foreign id and a missing id are indistinguishable."""
        queryset = self.mine(model) if model in OWNERS else self.shared(model)
        obj = queryset.filter(**lookup).first()
        if obj is None:
            raise Http404
        return obj

    def season(self, label, any_plan=False):
        """Aware (start, end) of a season the user may see. Malformed: 404. Outside the plan: 403 plan_limit.

        With ``any_plan`` the plan doesn't limit the season, for the user's own settings.
        """
        if self._user is None:
            raise ConfigError("Shared operations have no user season")
        # The pattern alone also accepts a trailing newline and non-ASCII digits
        if not (label.isascii() and len(label) == 9 and is_valid_season_label(label)):
            raise Http404
        try:
            bounds = get_season_bounds(int(label[:4]), self._user)
        except (ValueError, OverflowError):  # e.g. year 0000
            raise Http404
        if not any_plan and label not in filter_seasons_for_user([label], self._user):
            raise ApiError(403, "plan_limit")
        return bounds


def shared_data(reason):
    """Mark an operation as the same for every user. Goes under the route decorator."""

    def mark(view_func):
        view_func._shared_reason = reason
        return view_func

    return mark


class ScopedRouter(Router):
    """The only router the API accepts: it sets ``request.scope`` and rejects overrides of the base."""

    def __init__(self):
        super().__init__()  # no auth=, throttle= or other router-wide overrides

    def add_api_operation(self, path, methods, view_func, **kwargs):
        name = view_func.__name__
        if len(methods) != 1:
            raise ConfigError(f"{name}: one method per operation")
        if inspect.iscoroutinefunction(view_func) or inspect.isasyncgenfunction(view_func):
            raise ConfigError(f"{name}: async operations are not supported")
        for option in ("auth", "throttle"):
            if kwargs.get(option, NOT_SET) is not NOT_SET:
                raise ConfigError(f"{name}: {option} is set by the base")
        if not kwargs.get("include_in_schema", True):
            raise ConfigError(f"{name}: every operation is in the schema")
        if getattr(view_func, "csrf_exempt", False):
            raise ConfigError(f"{name}: CSRF cannot be switched off")
        response = kwargs.get("response", NOT_SET)
        if response is NOT_SET:
            raise ConfigError(f"{name}: response schema missing")
        reason = getattr(view_func, "_shared_reason", None)

        @wraps(view_func)
        def scoped(request, *args, **params):
            request.scope = Scope(None if reason else request.user)
            request._api_shared = bool(reason)
            result = view_func(request, *args, **params)
            # A ready-made success response would skip the response schema
            if not reason and isinstance(result, HttpResponseBase) and result.status_code < 300:
                raise TypeError(f"{name}: return data, not a response")
            return result

        responses = response if isinstance(response, dict) else {200: response}
        kwargs["response"] = {**{status: ErrorOut for status in DOCUMENTED_ERRORS}, **responses}
        kwargs["operation_id"] = kwargs.get("operation_id") or name
        if reason:
            kwargs["openapi_extra"] = {**(kwargs.get("openapi_extra") or {}), "x-shared": reason}
        super().add_api_operation(path, methods, scoped, **kwargs)

    def add_router(self, prefix, router, **kwargs):
        _check_mount(router, kwargs)
        super().add_router(prefix, router)


def _check_mount(router, kwargs):
    if kwargs or not isinstance(router, ScopedRouter):
        raise ConfigError("Mount a ScopedRouter, without options")


class CsrfSessionAuth(SessionAuth):
    """Session cookie, with the CSRF check answered in the API's error shape."""

    def _get_key(self, request):
        if check_csrf(request):
            raise ApiError(403, "csrf_failed")
        return request.COOKIES.get(self.param_name)


def _gate(request):
    if not settings.NEW_CLIENT_ENABLED:
        return error_response(404)
    if not request.user.is_authenticated:
        return error_response(401)
    if not client_enabled_for(request.user):
        return error_response(404)
    return None


def _boundary(view):
    """Order: gate, 404/405, CSRF (ninja auth), validation, endpoint. Everything leaves as JSON."""

    @wraps(view)
    def inner(request, *args, **kwargs):
        response = _gate(request)
        if response is None:
            try:
                response = view(request, *args, **kwargs)
            except Http404:
                response = error_response(404)
            if 300 <= response.status_code < 400 and response.status_code != 304:
                response = error_response(500)  # an API endpoint never redirects
            elif response.status_code >= 400 and not is_api_error(response):
                kept = {name: response[name] for name in ("Allow", "Retry-After") if name in response}
                response = error_response(response.status_code, headers=kept)
        # Only a successful shared operation may set its own caching
        may_override = response.status_code < 400 and getattr(request, "_api_shared", False)
        if not (may_override and response.has_header("Cache-Control")):
            response["Cache-Control"] = "private, no-store"
        # Whose answer it is: the client stores it for this user only (web/src/offline/store.ts)
        if request.user.is_authenticated and not getattr(request, "_api_shared", False):
            response["X-Slopelog-User"] = str(request.user.pk)
        return response

    inner.csrf_exempt = True  # ninja's cookie auth checks CSRF; Django's middleware would answer in HTML
    return inner


def _not_found(request):
    raise Http404


class V1Api(NinjaAPI):
    def __init__(self, urls_namespace="api-v1"):
        super().__init__(
            title="Slopelog",
            version="1",
            urls_namespace=urls_namespace,
            openapi_url=None,
            docs_url=None,
            auth=CsrfSessionAuth(),
            default_router=ScopedRouter(),
        )
        install_handlers(self)

    def add_router(self, prefix, router, **kwargs):
        _check_mount(router, kwargs)
        super().add_router(prefix, router)

    def schema(self):
        return self.get_openapi_schema(path_prefix="/api/v1/")

    @property
    def urls(self):
        patterns, app_name, namespace = super().urls
        ids = [op["operationId"] for methods in self.schema()["paths"].values() for op in methods.values()]
        duplicates = {name for name in ids if ids.count(name) > 1}
        if duplicates:
            raise ConfigError(f"Duplicate operation_id: {sorted(duplicates)}")
        patterns = [*patterns, re_path(r"", _not_found)]
        for pattern in patterns:
            pattern.callback = _boundary(pattern.callback)
        return patterns, app_name, namespace
