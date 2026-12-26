"""Write the ``django.mo`` of each language of ``core/locale`` from its ``django.po``. Needs no gettext, only babel."""

from pathlib import Path

from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from django.core.management.base import BaseCommand

LOCALE = Path(__file__).resolve().parents[2] / "locale"


class Command(BaseCommand):
    help = "Compile the German and French texts (core/locale) after a change of a .po file."

    def handle(self, *args, **options):
        for source in sorted(LOCALE.glob("*/LC_MESSAGES/django.po")):
            with source.open("rb") as file:
                catalog = read_po(file, locale=source.parts[-3], abort_invalid=True)
            with source.with_suffix(".mo").open("wb") as file:
                write_mo(file, catalog)
            self.stdout.write(f"{source.parts[-3]}: {len(catalog)} texts")
