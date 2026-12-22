import json

from django.conf import settings
from django.core.management.base import BaseCommand
from ninja.responses import NinjaJSONEncoder

from api.v1 import api

SCHEMA_FILE = settings.BASE_DIR / "api" / "schema" / "v1.json"


def render_schema():
    return json.dumps(api.schema(), cls=NinjaJSONEncoder, indent=2, sort_keys=True) + "\n"


class Command(BaseCommand):
    help = "Write the /api/v1/ schema to api/schema/v1.json"

    def handle(self, *args, **options):
        SCHEMA_FILE.write_text(render_schema(), encoding="utf-8")
        self.stdout.write(f"Wrote {SCHEMA_FILE.relative_to(settings.BASE_DIR)}")
