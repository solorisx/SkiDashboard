"""Daily check of the database for two conditions that need a repair by hand, reported by error mail.

A finding is logged as ERROR, which mails it (core/error_reports.py), on the first run that sees it, again two days
later (the first mail may be lost) and then every 7 days. The runs in between log a WARNING. Not the next day: a mail
of the same kind is held back for 24 hours, so a run a few seconds earlier in the day than the first would send none.
Repairs: docs/dev-guide.md, "Database check".
"""

import logging
from datetime import date

from django.conf import settings
from django.core.cache import cache
from django.db import connection, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

REMEMBER_FOR = 30 * 86400  # seconds
SECOND_REPORT_AFTER_DAYS = 2  # more than the 24 hours for which core/error_reports.py holds a kind back
REPEAT_AFTER_DAYS = 7

# Both need no special rights. A row means a finding: (recorded or installed version, the version there is now)
SORTING_SQL = """
SELECT datcollversion, pg_database_collation_actual_version(oid) FROM pg_database
WHERE datname = current_database() AND datcollversion IS NOT NULL
  AND datcollversion IS DISTINCT FROM pg_database_collation_actual_version(oid)
"""
POSTGIS_SQL = """
SELECT installed_version, default_version FROM pg_available_extensions
WHERE name = 'postgis' AND installed_version IS NOT NULL
  AND installed_version IS DISTINCT FROM default_version
"""


# One class for each finding: a mail names the class and nothing else
class DatabaseSortingVersionChanged(Exception):
    pass


class PostgisVersionChanged(Exception):
    pass


class DatabaseCheckFailed(Exception):
    pass


def run():
    """Run both queries, log what they find and end with one INFO line. Returns the number of findings."""
    checks = (
        ("sorting", SORTING_SQL, DatabaseSortingVersionChanged, "sorting version %s recorded, %s provided"),
        ("PostGIS", POSTGIS_SQL, PostgisVersionChanged, "PostGIS %s installed, %s available"),
    )
    findings = 0
    failed = []
    for name, sql, finding, message in checks:
        try:
            # A transaction of its own, so that a failing query leaves the other one usable
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql)
                row = cursor.fetchone()
        except Exception:
            # The text of the error is left out: it may name the database or its address
            failed.append(name)
            continue
        if row is None:
            _forget(finding)
        else:
            findings += 1
            _report(finding, message, *row)

    if failed:
        findings += 1
        _report(DatabaseCheckFailed, "the query failed for: %s", ", ".join(failed))
    else:
        _forget(DatabaseCheckFailed)

    if findings:
        logger.info("Database check: %d findings", findings)
    else:
        logger.info("Database check: ok")
    return {"findings": findings}


def _report(finding, message, *args):
    logger.log(_level(finding), "Database check: " + message, *args, exc_info=finding())


def _key(finding):
    # "zz-": the database cache culls in key order, so these outlive the other entries
    return f"zz-database-check:{finding.__name__}"


def _level(finding):
    """ERROR if the finding is due for a mail, else WARNING.

    The cache holds the day of the last ERROR and their number. Without mails, or a cache that works: ERROR each run.
    """
    if not settings.ERROR_REPORT_EMAIL:
        return logging.ERROR
    key = _key(finding)
    today = timezone.now().date()
    try:
        if cache.add(key, (today.isoformat(), 1), REMEMBER_FOR):
            return logging.ERROR
        entry = cache.get(key)
        # The database cache answers False to add() for a database error too
        if entry is None:
            return logging.ERROR
        last, count = entry
        if (today - date.fromisoformat(last)).days < (SECOND_REPORT_AFTER_DAYS if count == 1 else REPEAT_AFTER_DAYS):
            return logging.WARNING
        cache.set(key, (today.isoformat(), count + 1), REMEMBER_FOR)
    except Exception:
        pass
    return logging.ERROR


def _forget(finding):
    """The finding is gone: should it come back, it is new."""
    try:
        cache.delete(_key(finding))
    except Exception:
        logger.warning("Database check: the cache did not answer")
