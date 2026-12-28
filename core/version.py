"""The release and commit the app runs (ADR-0018)."""

import os
import re
from pathlib import Path

from django.conf import settings

RELEASE_FILE = Path(settings.BASE_DIR) / "release.txt"  # written by the Dockerfile, not committed


def version():
    """ "1.3.2 (d0d24d30)", the short commit alone without a number, "" without a commit."""
    commit = os.getenv("RAILWAY_GIT_COMMIT_SHA", "")
    if not re.fullmatch("[0-9a-fA-F]+", commit):
        return ""
    try:
        number = RELEASE_FILE.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        number = ""
    return f"{number} ({commit[:8]})" if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", number) else commit[:8]
