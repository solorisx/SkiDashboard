"""Cross-user walk: every operation in the schema must have a case, and every case must prove isolation."""

import ast
import copy
import json
import re
from dataclasses import dataclass, field
from typing import Callable

from django.core.cache import cache
from django.test import Client, override_settings

from .base import OWNERS

ID_NAME = re.compile(r"(^|_)ids?(\[\])?$")
PAGING = {"query.page", "query.page_size"}
MISSING_ID = 10**9


def _nothing(*args):
    return {}


@dataclass(frozen=True)
class Case:
    """``owned``/``shared``/``plain`` classify every request field, e.g. "path.day_id", "body.rides[].lift_id".

    ``shared_setup()`` creates objects common to all users and returns {shared field: id}.
    ``make(owner, shared_values)`` adds owner's rows on those objects and returns {owned field: id}.
    ``plain`` maps the remaining fields to a value to send.
    """

    make: Callable = _nothing
    shared_setup: Callable = _nothing
    owned: frozenset = frozenset()
    shared: frozenset = frozenset()
    plain: dict = field(default_factory=dict)


def operations(api):
    schema = api.schema()
    for path, methods in schema["paths"].items():
        for method, operation in methods.items():
            yield (method.upper(), path), operation, schema


def request_fields(operation, schema):
    """(all leaf fields, problems). Bodies whose keys can't be listed are problems."""
    found, problems = set(), []

    def visit(node, where, seen=()):
        if "$ref" in node:
            name = node["$ref"].rsplit("/", 1)[1]
            if name in seen:
                problems.append(f"{where}: recursive schema")
                return
            return visit(schema["components"]["schemas"][name], where, (*seen, name))
        variants = [v for key in ("anyOf", "oneOf", "allOf") for v in node.get(key, []) if v.get("type") != "null"]
        if variants:
            for variant in variants:
                visit(variant, where, seen)
        elif node.get("type") == "array":
            if where in ("body",):
                problems.append(f"{where}: root array")
            else:
                visit(node.get("items", {}), f"{where}[]", seen)
        elif node.get("type") == "object" or "properties" in node:
            if not node.get("properties") or node.get("additionalProperties"):
                problems.append(f"{where}: free-form object")
            for name, child in node.get("properties", {}).items():
                visit(child, f"{where}.{name}", seen)
        elif "type" in node or "enum" in node or "const" in node:
            found.add(where)
        else:
            problems.append(f"{where}: untyped")

    for parameter in operation.get("parameters", []):
        visit(parameter["schema"], f"{parameter['in']}.{parameter['name']}")
    for content_type, content in operation.get("requestBody", {}).get("content", {}).items():
        if content_type != "application/json":
            problems.append(f"body: {content_type} is not supported by the walk")
        else:
            visit(content["schema"], "body")
    return found, problems


@dataclass(frozen=True)
class _OwnThen:
    """In a list: a valid element first, then the same element with ``other``."""

    own: object
    other: object


def _put(target, parts, value):
    name, rest = parts[0], parts[1:]
    if name.endswith("[]"):
        items = target.setdefault(name[:-2], [])
        if isinstance(value, _OwnThen):
            if not rest:
                items[:] = [value.own, value.other]
                return
            if not items:
                items.append({})
            _put(items[0], rest, value.own)
            items.append(copy.deepcopy(items[0]))
            _put(items[1], rest, value.other)
        elif not rest:
            items[:] = [value]
        else:
            if not items:
                items.append({})
            _put(items[0], rest, value)
    elif rest:
        _put(target.setdefault(name, {}), rest, value)
    else:
        target[name] = value


def _call(client, method, path, values):
    parts = {"path": {}, "query": {}, "body": {}}
    for where, value in values.items():
        location, _, rest = where.partition(".")
        _put(parts[location], rest.split("."), copy.deepcopy(value))
    data = json.dumps(parts["body"]) if parts["body"] else ""
    url = path.format(**parts["path"])
    return client.generic(method, url, data, content_type="application/json", query_params=parts["query"])


def _rows(user):
    return {
        model: list(model._default_manager.filter(**{p: user}).order_by("pk").values()) for model, p in OWNERS.items()
    }


def _login(user):
    client = Client()
    client.force_login(user)
    return client


def check_case(key, operation, schema, case, user_a, user_b, no_user_data=False):
    """Problems of one operation. B is the caller under test, A the other user."""
    method, path = key
    fields, problems = request_fields(operation, schema)
    declared = set(case.owned) | set(case.shared) | set(case.plain)
    problems += [f"{f}: not declared" for f in sorted(fields - declared - PAGING)]
    problems += [f"{f}: declared but not in the schema" for f in sorted(declared - fields)]
    problems += [f"{f}: an id cannot be plain" for f in sorted(case.plain) if ID_NAME.search(f)]
    is_shared = "x-shared" in operation
    if is_shared and case.owned:
        problems.append("shared operation with owned ids")
    if problems:
        return [f"{method} {path}: {p}" for p in problems]

    client_a, client_b = _login(user_a), _login(user_b)
    shared = case.shared_setup()
    base = {**case.plain, **shared}
    if set(shared) != set(case.shared):
        problems.append("shared_setup() must return a value for each shared field")

    def call(client, values, warm=False):
        if not warm:
            cache.clear()
        return _call(client, method, path, {**base, **values})

    own = case.make(user_b, shared) if case.owned else {}
    reads = method == "GET"
    if reads:
        before_b = call(client_b, own)
        before_a = None if case.owned else call(client_a, {})
        if before_b.status_code != 200:
            problems.append(f"B's own request gives {before_b.status_code}")

    rows = _rows(user_a)
    theirs = case.make(user_a, shared)
    if set(theirs) != set(case.owned) or set(own) != set(case.owned):
        problems.append("make() must return a value for each owned field")
        return [f"{method} {path}: {p}" for p in problems]
    if _rows(user_a) == rows and not no_user_data:
        problems.append("make() creates no data for A")
    rows = _rows(user_a)

    if reads:
        if call(client_b, own).content != before_b.content:
            problems.append("B's response changes with A's data")
        cache.clear()
        after_a = call(client_a, theirs, warm=True)
        if call(client_b, own, warm=True).content != before_b.content:
            problems.append("B's response changes after A's request (cache)")
        if after_a.status_code != 200:
            problems.append(f"A's own request gives {after_a.status_code}")
        if is_shared:
            if not (after_a.content == before_a.content == before_b.content):
                problems.append("shared response differs between users or with user data")
        elif not case.owned and not no_user_data and after_a.content == before_a.content:
            problems.append("A's own response doesn't show A's data")

    for name in sorted(case.owned):
        rest = {other: value for other, value in own.items() if other != name}
        in_list = "[]" in name
        foreign = call(client_b, {**rest, name: _OwnThen(own[name], theirs[name]) if in_list else theirs[name]})
        missing = call(client_b, {**rest, name: _OwnThen(own[name], MISSING_ID) if in_list else MISSING_ID})
        if foreign.status_code != 404:
            problems.append(f"{name}: foreign id gives {foreign.status_code}")
        if foreign.content != missing.content or missing.status_code != 404:
            problems.append(f"{name}: foreign and missing id differ")
    if not reads:
        response = call(client_b, own)
        if response.status_code >= 300:
            problems.append(f"B's own request gives {response.status_code}")
    if _rows(user_a) != rows:
        problems.append("B changed A's rows")
    if not reads and call(client_a, theirs).status_code >= 300:
        problems.append("A's own request fails")
    return [f"{method} {path}: {p}" for p in problems]


def cross_user_problems(api, cases, user_a, user_b, shared_operations=frozenset(), no_user_data=frozenset()):
    """All problems of an API. The two sets are pinned in the test: shared operations, and reads without user rows."""
    found = {key: (operation, schema) for key, operation, schema in operations(api)}
    problems = [f"{m} {p}: no case" for m, p in sorted(found.keys() - cases.keys())]
    problems += [f"{m} {p}: case without operation" for m, p in sorted(cases.keys() - found.keys())]
    marked = {key for key, (operation, _) in found.items() if "x-shared" in operation}
    problems += [f"{m} {p}: shared marker and pinned list differ" for m, p in sorted(marked ^ set(shared_operations))]
    ids = frozenset({user_a.pk, user_b.pk})
    with override_settings(NEW_CLIENT_ENABLED=True, NEW_CLIENT_USER_IDS=ids):
        for key in sorted(found.keys() & cases.keys()):
            problems += check_case(key, *found[key], cases[key], user_a, user_b, no_user_data=key in no_user_data)
    return problems


BANNED = {
    "objects", "_default_manager", "_base_manager", "raw", "connection", "connections", "get_model",
    "get_object_or_404", "get_list_or_404", "get_user_model",
}  # fmt: skip
BANNED_ON_REQUEST = {"GET", "POST", "FILES", "body", "read"}


def banned_names(source):
    """(line, name) of every way around ``request.scope`` or the declared inputs."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute):
            on_request = isinstance(node.value, ast.Name) and node.value.id == "request"
            if node.attr in BANNED or (on_request and node.attr in BANNED_ON_REQUEST):
                yield node.lineno, node.attr
        elif isinstance(node, ast.Name) and node.id in BANNED:
            yield node.lineno, node.id
        elif isinstance(node, ast.ImportFrom):
            yield from ((node.lineno, alias.name) for alias in node.names if alias.name in BANNED)
