"""Clean a local copy of the production database before it is used (docs/dev-guide.md, "Compare Parser Results").

Every table and every text, JSON or binary column has to be listed here, and so has any column the models don't have. An
unknown one stops the command, so that nobody forgets a new one; ``core/tests_clean_copy.py`` says so before that.
"""

from ipaddress import ip_address

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

LOCAL_HOSTS = ("", "localhost", "127.0.0.1", "::1", "db")  # "db" is the service in docker-compose.yaml
SUFFIX = "_copy"  # a tunnel makes another database look local, but not its name

# Emptied. A dump for tests leaves their rows out (dev guide)
EMPTY = """account_emailaddress account_emailconfirmation activities_ignoredsource activities_polarconnection
    activities_stravasyncsettings core_datadownload core_datadownloadpart django_admin_log django_cache_table
    django_session mfa_authenticator socialaccount_socialaccount socialaccount_socialapp
    socialaccount_socialtoken""".split()

LONG_AGO = "timestamptz '2000-01-01 00:00+00'"  # for a date that can't be empty

# table: {column: its new value, in SQL}
CLEAN = {
    "auth_user": {
        "password": "'!'",
        "username": "'copy-user-' || id",
        "first_name": "''",
        "last_name": "''",
        "email": "'user' || id || '@slopelog.invalid'",
        "last_login": "NULL",
        "date_joined": LONG_AGO,
    },
    "core_userprofile": {
        "premium_payment_source": "NULL",
        "premium_granted_by_id": "NULL",
        # Without its dates a membership has no end: one that is over is switched off
        "is_premium": "is_premium AND (premium_expires_at IS NULL OR premium_expires_at > now())",
        "premium_expires_at": "NULL",
        "premium_granted_at": "NULL",
        "last_strava_sync": "NULL",
        "created_on": LONG_AGO,
        "modified_on": LONG_AGO,
        "opt_in_summary_email": "false",
        "opt_in_newsletter": "false",
        "opt_in_strava_write": "false",
    },
    "activities_activity": {"name": "'Day ' || id", "device_name": "NULL", "sport_profile_name": "''"},
    "activities_storedtrack": {"device_name": "NULL"},
    "activities_trip": {"name": "auto_name", "name_modified": "false"},
    "activities_uploadedfile": {"original_name": "'file-' || id", "title": "''", "error": "''"},
    "cost_ticketprice": {"name": "CASE WHEN user_id IS NULL THEN name END"},  # general prices keep theirs
}

# table: its other text, JSON and binary columns, which stay. The parser comparisons need the tracks and their ids
KEEP = {
    "activities_activity": "summary_polyline polyline type cost_currency value_currency timezone",
    "activities_activitybadge": "",
    "activities_activityparserprofile": "operation",
    "activities_activitypistesegment": "",
    "activities_activitysource": "provider external_id",
    "activities_badge": "name description icon rarity natural_key sort_key",
    "activities_lap": "",
    "activities_liftride": "",
    "activities_pisteride": "",
    "activities_record": "",
    "activities_ridecorrection": "kind before after",
    "activities_storedtrack": "data sport_type",
    "activities_trip": "auto_name",
    "activities_uploadedfile": "sha256 data status sport_type",
    "auth_group": "name",
    "auth_group_permissions": "",
    "auth_permission": "name codename",
    "auth_user": "",
    "auth_user_groups": "",
    "auth_user_user_permissions": "",
    "core_premiumconfig": "",
    "core_userprofile": "language timezone excluded_lift_types premium_plan",
    "cost_comparisonrate": "currency",
    "cost_passoffer": "price_currency source_url",
    "cost_seasonpass": "price_currency",
    "cost_ticketprice": "price_currency",
    "django_content_type": "app_label model",
    "django_migrations": "id app name applied",
    "osm_aerialway": "aerialway name",
    "osm_aerialway_station_nodes": "",
    "osm_node": "tags",
    "osm_piste": "name piste_difficulty piste_grooming piste_type ref",
    "osm_pistesegment": "",
    "osm_pistesegment_piste": "",
    "osm_region": "code country name name_en name_de name_fr",
    "osm_skiarea": "name url wikipedia tags daypass_price_currency seasonpass_price_currency country",
    "osm_skiarea_ways": "",
    "osm_skiareaboundary": "name daypass_price_currency seasonpass_price_currency",
    "osm_skiareaboundary_ways": "",
    "osm_skiareanetwork": "name season_pass_price_currency",
    "osm_skiareanetworkmember": "valid_during",
    "osm_station": "name station",
    "osm_way": "tags",
    "osm_waynode": "",
}

# Columns of any other type have to be listed, also if a model has them
PLAIN = ["bigint", "boolean", "date", "double precision", "geometry", "integer", "interval", "numeric", "smallint"]
PLAIN += ["timestamp with time zone"]


def all_columns(cursor):
    """{table: {column: whether it has to be listed}}, without the tables that belong to an extension (PostGIS)."""
    cursor.execute(
        """SELECT c.oid::regclass::text, a.attname, format_type(a.atttypid, NULL) <> ALL(%s)
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
        WHERE c.relkind IN ('r', 'p', 'm', 'f') AND n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'
        AND NOT EXISTS (SELECT 1 FROM pg_depend d
                        WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e')
        ORDER BY 1, a.attnum""",
        [PLAIN],
    )
    tables = {}
    for table, column, to_list in cursor.fetchall():
        tables.setdefault(table, {})[column] = to_list
    return tables


def kept_models():
    return [m for m in apps.get_models(include_auto_created=True) if m._meta.db_table in KEEP]


def unlisted(tables):
    in_models = {m._meta.db_table: {field.column for field in m._meta.local_concrete_fields} for m in kept_models()}
    found = []
    for table, columns in tables.items():
        if table in EMPTY:
            continue
        if table not in KEEP:
            found.append(table)
            continue
        known = {*KEEP[table].split(), *CLEAN.get(table, ())}
        for column, to_list in columns.items():
            if column not in known and (to_list or column not in in_models.get(table, ())):
                found.append(f"{table}.{column}")
    return found


def delete(cursor, table, where):
    """Delete rows and first the rows that refer to them. An optional reference is emptied, unless it says whose the
    row is: a user's own price would become a general one."""
    cursor.execute(
        """SELECT conrelid::regclass::text, a.attname, a.attnotnull FROM pg_constraint
        JOIN pg_attribute a ON a.attrelid = conrelid AND a.attnum = conkey[1]
        WHERE contype = 'f' AND confrelid = %s::regclass""",
        [table],
    )
    for child, column, required in cursor.fetchall():
        referring = f"{column} IN (SELECT id FROM {table} WHERE {where})"
        if required or column == "user_id":
            delete(cursor, child, referring)
        else:
            cursor.execute(f"UPDATE {child} SET {column} = NULL WHERE {referring}")
    cursor.execute(f"DELETE FROM {table} WHERE {where}")


def left_over(cursor, tables):
    """Columns that refer to a deleted row. ``delete`` follows the database's foreign keys; a restore can lose one."""
    found = []
    for model in kept_models():
        table = model._meta.db_table
        for field in model._meta.local_concrete_fields:
            if table.startswith("osm_") or not field.is_relation or field.column not in tables.get(table, {}):
                continue
            parent = field.related_model._meta.db_table
            cursor.execute(f"""SELECT EXISTS (SELECT 1 FROM {table} t WHERE t.{field.column} IS NOT NULL
                AND NOT EXISTS (SELECT 1 FROM {parent} p WHERE p.{field.target_field.column} = t.{field.column}))""")
            if cursor.fetchone()[0]:
                found.append(f"{table}.{field.column}")
    return found


def check_database(name):
    host = connection.settings_dict["HOST"] or ""
    if settings.ON_CLOUD:
        raise CommandError("Refused: not on a cloud deployment")
    if host not in LOCAL_HOSTS:
        raise CommandError("Refused: the database host is not local")
    if connection.settings_dict["NAME"] != name:
        raise CommandError("Refused: the settings name another database")
    # Where the connection really goes: PGHOST and the like can lead elsewhere
    connection.ensure_connection()
    info = connection.connection.info
    address = ip_address(info.hostaddr or "::1")  # empty for a socket
    if not (address.is_loopback or (host == "db" and address.is_private)):
        raise CommandError("Refused: the database host is not local")
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        connected = cursor.fetchone()[0]
    if not connected.endswith(SUFFIX):
        raise CommandError(f"Refused: the name of the database must end in {SUFFIX}")
    if connected != name:
        raise CommandError("Refused: connected to another database")


class Command(BaseCommand):
    help = "Remove sign-ins, tokens, names and other people's days from a local copy of the production database."

    def add_arguments(self, parser):
        parser.add_argument("database", help="name of the database to clean, as in the settings; ends in _copy")
        days = parser.add_mutually_exclusive_group(required=True)
        days.add_argument("--keep-user", type=int, metavar="ID", help="delete every other user with their days")
        days.add_argument(
            "--keep-all-days",
            action="store_true",
            help="keep all users' days: names and e-mail addresses are removed from the tables, but tracks, dates of "
            "days, prices and uploaded files stay as they are. A file can hold its author's name and e-mail address",
        )

    def handle(self, *args, database, keep_user, **options):
        check_database(database)
        with transaction.atomic(), connection.cursor() as cursor:
            tables = all_columns(cursor)
            if found := unlisted(tables):
                raise CommandError(
                    f"Refused: not known in clean_copy.py: {', '.join(found)}. If it is left over from an experiment, "
                    "drop it from this copy; if not, list it in clean_copy.py: in CLEAN with a new value, or in KEEP "
                    "if it says nothing about a person"
                )
            if keep_user is not None:
                cursor.execute("SELECT 1 FROM auth_user WHERE id = %s", [keep_user])
                if not cursor.fetchone():
                    raise CommandError("Refused: no user with this id")
            if present := [table for table in EMPTY if table in tables]:
                cursor.execute(f"TRUNCATE {', '.join(present)}")
            for table, values in CLEAN.items():
                # A copy of an older release can lack a column
                if new := [
                    f"{column} = {value}" for column, value in values.items() if column in tables.get(table, {})
                ]:
                    cursor.execute(f"UPDATE {table} SET {', '.join(new)}")
            if keep_user is not None:
                delete(cursor, "auth_user", f"id <> {keep_user}")
                if found := left_over(cursor, tables):
                    raise CommandError(
                        f"Refused: rows of deleted users would be left: {', '.join(found)}. A foreign key is missing: "
                        "did the restore report errors?"
                    )
            # The planner's statistics hold samples of the old values
            cursor.execute(f"ANALYZE {', '.join(table for table in KEEP if table in tables)}")
            cursor.execute("SELECT (SELECT count(*) FROM auth_user), (SELECT count(*) FROM activities_activity)")
            users, days = cursor.fetchone()
        self.stdout.write(f"Cleaned: {users} users and {days} days are left")
