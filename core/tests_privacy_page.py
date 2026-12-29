"""The privacy page: what it has to say, in each language. That the three belong together: core/tests_legal_pages.py."""

import re
from html.parser import HTMLParser
from urllib.parse import urlparse

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.html import strip_tags

from core.languages import KNOWN
from core.models import UserProfile
from core.tests_languages import live_languages
from core.tests_layout import old_page

# The name the article uses for each host the old pages load files from. A new host fails until it is added to both.
HOST_NAMES = {
    "fonts.googleapis.com": "Google Fonts",
    "fonts.gstatic.com": "Google Fonts",
    "cdn.jsdelivr.net": "jsDelivr",
    "cdnjs.cloudflare.com": "cdnjs",
    "unpkg.com": "unpkg",
    "code.jquery.com": "jQuery",
    "kit.fontawesome.com": "Font Awesome",
}
OSM_POLICY = "https://wiki.osmfoundation.org/wiki/Privacy_Policy"
DEFAULT_TILES = {"MAP_TILE_URL": "https://tile.openstreetmap.org/{z}/{x}/{y}.png", "MAP_TILE_API_KEY": ""}
TURNSTILE = {"TURNSTILE_SITE_KEY": "site-key", "TURNSTILE_SECRET_KEY": "secret-key"}
NO_TURNSTILE = {"TURNSTILE_SITE_KEY": "", "TURNSTILE_SECRET_KEY": ""}
POLAR = {"POLAR_CLIENT_ID": "invented-client", "POLAR_CLIENT_SECRET": "invented-key"}
NO_POLAR = {"POLAR_CLIENT_ID": "", "POLAR_CLIENT_SECRET": ""}
SWITCHES_OFF = {
    "PREMIUM_ENABLED": False,
    "BULK_IMPORT_ENABLED": False,
    "ERROR_REPORT_EMAIL": "",
    **NO_TURNSTILE,
    **NO_POLAR,
}
SWITCHES_ON = {
    "PREMIUM_ENABLED": True,
    "BULK_IMPORT_ENABLED": True,
    "ERROR_REPORT_EMAIL": "owner@example.com",
    **TURNSTILE,
    **POLAR,
}

# English, German, French
DATE = (
    "Last changed: 29 December 2026",
    "Zuletzt geändert: 29. Dezember 2026",
    "Dernière modification : 29 décembre 2026",
)
DOWNLOAD = (
    "You can download your data, with your original uploads (without some recording details, uploads above 10 MB on "
    "request), correct it, disconnect Strava and delete your account.",
    "Du kannst deine Daten herunterladen, mit den Originalen deiner hochgeladenen Dateien (ohne einige Angaben der "
    "Aufzeichnung, hochgeladene Dateien über 10 MB auf Anfrage), sie korrigieren, Strava trennen und dein Konto löschen.",
    "Vous pouvez télécharger vos données, avec les originaux de vos fichiers importés (sans certains détails de "
    "l’enregistrement, fichiers importés de plus de 10 Mo sur demande), les corriger, déconnecter Strava et supprimer "
    "votre compte.",
)
PREPARED = (
    "A prepared download is kept for 24 hours and then deleted. Until then it holds what you had when you prepared it, "
    "even if you delete a day. Backups made in that time can contain it.",
    "Ein vorbereiteter Download wird 24 Stunden behalten und dann gelöscht. Bis dahin enthält er, was du beim "
    "Vorbereiten hattest, auch wenn du einen Tag löschst. Backups aus dieser Zeit können ihn enthalten.",
    "Un téléchargement préparé est gardé pendant 24 heures, puis supprimé. Jusque-là, il contient ce que vous aviez au "
    "moment de le préparer, même si vous supprimez une journée. Les sauvegardes faites pendant ce temps peuvent le "
    "contenir.",
)
DELETED_DAY = (
    "Deleting an activity deletes its uploaded file. Its number at the service it came from, or a checksum of its file, "
    "is kept with its start and end until you restore it, so that it doesn't come back by itself.",
    "Das Löschen einer Aktivität löscht die dafür hochgeladene Datei. Ihre Nummer beim Dienst, von dem sie kam, oder "
    "eine Prüfsumme ihrer Datei wird mit ihrem Anfang und Ende behalten, bis du sie wiederherstellst, damit sie nicht "
    "von selbst zurückkommt.",
    "Supprimer une activité supprime le fichier importé pour elle. Son numéro auprès du service d’où elle vient, ou "
    "une somme de contrôle de son fichier, est conservé avec son début et sa fin jusqu’à ce que vous la restauriez, "
    "pour qu’elle ne revienne pas d’elle-même.",
)
GONE_ON_STRAVA = (
    "If you delete an imported activity on Strava or make it private there, it is deleted here too. With private "
    "activities on, and until you connect again after switching them off, those made private stay. Days imported from "
    "your own file stay.",
    "Wenn du eine importierte Aktivität auf Strava löschst oder dort auf privat stellst, wird sie auch hier gelöscht. "
    "Sind private Aktivitäten eingeschaltet, und nach dem Ausschalten, bis du Strava neu verbindest, bleiben jene, die "
    "auf privat gestellt werden. Tage, die aus deiner eigenen Datei importiert wurden, bleiben.",
    "Si, sur Strava, vous supprimez une activité importée ou la rendez privée, elle est aussi supprimée ici. Quand les "
    "activités privées sont activées, et après leur désactivation jusqu’à ce que vous connectiez Strava à nouveau, "
    "celles qui sont rendues privées restent. Les journées importées depuis votre propre fichier restent.",
)
PRIVATE = (
    "Activities only you can see are requested only if you switch that on. Tracks then include the start and end you "
    "hide on Strava, even after switching it off, until you connect again. Tracks already here keep them.",
    "Aktivitäten, die nur du sehen kannst, werden nur angefordert, wenn du das einschaltest. Aufzeichnungen enthalten "
    "dann auch Anfang und Ende, die du auf Strava verbirgst, selbst nach dem Ausschalten, bis du Strava neu "
    "verbindest. Aufzeichnungen, die schon hier sind, behalten sie.",
    "Les activités que personne d’autre que vous ne peut voir ne sont demandées que si vous activez cette option. Les "
    "tracés comprennent alors aussi le début et la fin que vous masquez sur Strava, même après la désactivation, "
    "jusqu’à ce que vous connectiez Strava à nouveau. Les tracés déjà présents ici les gardent.",
)
BULK = (
    "only the file's details and the error are kept. From a Strava export, only files counted as ski or snowboard days "
    "are sent, with their name, type and Strava number. This includes private activities. Without the export's "
    "activity list, all chosen GPX and FIT files are sent.",
    "werden nur die Angaben zur Datei und der Fehler behalten. Aus einem Strava-Export werden nur Dateien gesendet, "
    "die als Ski- oder Snowboardtage zählen, mit ihrem Namen, ihrem Typ und ihrer Strava-Nummer. Private Aktivitäten "
    "sind dabei. Ohne die Aktivitätenliste des Exports werden alle gewählten GPX- und FIT-Dateien gesendet.",
    "seules les informations sur le fichier et l’erreur sont conservées. D’un export Strava, seuls sont envoyés les "
    "fichiers comptés comme journées de ski ou de snowboard, avec leur nom, leur type et leur numéro Strava. Les "
    "activités privées sont comprises. Sans la liste d’activités de l’export, tous les fichiers GPX et FIT choisis "
    "sont envoyés.",
)
EXPORT = ("From a Strava export", "Aus einem Strava-Export", "D’un export Strava")
ERROR_REPORTS = (
    "It also sends the operator error reports: type, code location, page or job.",
    "Er sendet dem Betreiber auch Fehlerberichte: Art, Stelle im Code, Seite oder Hintergrundaufgabe.",
    "Il envoie aussi à l’exploitant des rapports d’erreur : type, emplacement dans le code, page ou tâche.",
)
MAIL_SERVICE = (
    "receives your address, the messages sent to you and the feedback you send.",
    "erhält deine Adresse, die Nachrichten an dich und das Feedback, das du sendest.",
    "reçoit votre adresse, les messages qui vous sont envoyés et les commentaires que vous envoyez.",
)
WHAT_STAYS = (
    "Server logs, any backups, feedback you sent and the operator's sign-up notice (account and "
    "profile number, date and way of sign-up) stay.",
    "Serverprotokolle, allfällige Backups, Feedback, das du gesendet hast, und die Meldung deiner Registrierung an den "
    "Betreiber (Benutzer- und Profilnummer, Datum und Art der Registrierung) bleiben.",
    "Les journaux du serveur, les éventuelles sauvegardes, les commentaires que vous avez envoyés et l’avis de votre "
    "inscription à l’exploitant (numéros de compte et de profil, date et mode d’inscription) restent.",
)
BROWSER = (
    "Your browser stores display choices and your account number. Your browser may keep copies of your ski days and "
    "areas for offline use. Signing out deletes them.",
    "Dein Browser speichert, was du für die Anzeige gewählt hast, und deine Benutzernummer. Dein Browser kann Kopien "
    "deiner Skitage und Gebiete behalten, damit du sie offline nutzen kannst. Beim Abmelden werden diese Kopien "
    "gelöscht.",
    "Votre navigateur enregistre vos choix d’affichage et votre numéro de compte. Votre navigateur peut garder des "
    "copies de vos journées de ski et de vos domaines pour une utilisation hors ligne. Se déconnecter de Slopelog "
    "supprime ces copies.",
)
COUNTING = (
    "This data shows your ski days, helps improve lift detection and is used to count how many people use Slopelog. It "
    "is not sold.",
    "Diese Daten zeigen deine Skitage, helfen, die Erkennung der Bahnen zu verbessern, und werden verwendet, um zu "
    "zählen, wie viele Leute Slopelog nutzen. Sie werden nicht verkauft.",
    "Ces données montrent vos journées de ski, aident à améliorer la détection des remontées et servent à compter "
    "combien de personnes utilisent Slopelog. Elles ne sont pas vendues.",
)
OLD_APP = (
    "The old app loads files from Google Fonts, jsDelivr, cdnjs, unpkg, jQuery and Font Awesome.",
    "Die alte App lädt Dateien von Google Fonts, jsDelivr, cdnjs, unpkg, jQuery und Font Awesome.",
    "L’ancienne app charge des fichiers depuis Google Fonts, jsDelivr, cdnjs, unpkg, jQuery et Font Awesome.",
)
TILES_FROM = ("tiles from", "Kacheln von", "tuiles depuis")
SIGN_UP = (
    "Sign-up uses Cloudflare Turnstile",
    "Die Registrierung verwendet Cloudflare Turnstile",
    "L’inscription utilise Cloudflare Turnstile",
)
RETENTION = ("are deleted after 12 days.", "werden nach 12 Tagen gelöscht.", "sont supprimés après 12 jours.")
PAYMENT_NUMBER = (
    "server logs also keep the payment number.",
    "die Serverprotokolle behalten auch die Nummer der Zahlung.",
    "les journaux du serveur conservent aussi le numéro du paiement.",
)
NOT_MEMBERS = (
    "This doesn't apply to accounts with a membership.",
    "Das gilt nicht für Konten mit einer Mitgliedschaft.",
    "Cela ne s’applique pas aux comptes avec une adhésion.",
)
POLAR_STORED = (
    "Polar, if connected: access tokens and alpine ski and snowboard days with GPS track, times, heights, heart rate "
    "and device. Also Polar's numbers for recent ski sessions without a track.",
    "Polar, falls verbunden: Zugriffstokens und Tage der Sportarten Ski alpin und Snowboard mit GPS-Spur, Zeiten, "
    "Höhen, Herzfrequenz und Gerät. Auch die Nummern der letzten Skitrainings ohne GPS-Spur.",
    "Polar, s’il est connecté : jetons d’accès et journées de ski alpin et de snowboard avec tracé GPS, heures, "
    "altitudes, fréquence cardiaque et appareil. Aussi les numéros des séances de ski récentes sans tracé.",
)
POLAR_SECTION = (
    "Polar Slopelog reads the list of your training sessions, up to ten years back. Polar sends all sports in it, with "
    "heart rate and notes. Only alpine skiing and snowboarding is imported; the rest is not stored. If you delete a "
    "session at Polar, its day stays here until you delete it here. A day you deleted on Strava can come from Polar if "
    "it is still there. Other services",
    "Polar Slopelog liest die Liste deiner Trainings, bis zu zehn Jahre zurück. Polar sendet darin alle Sportarten, mit "
    "Herzfrequenz und Notizen. Importiert werden nur Ski alpin und Snowboard; der Rest wird nicht gespeichert. Wenn du "
    "ein Training bei Polar löschst, bleibt sein Tag hier, bis du ihn hier löschst. Ein Tag, den du auf Strava gelöscht "
    "hast, kann von Polar kommen, wenn er dort noch vorhanden ist. Andere Dienste",
    "Polar Slopelog lit la liste de vos séances d’entraînement, jusqu’à dix ans en arrière. Polar y envoie tous les "
    "sports, avec la fréquence cardiaque et les notes. Seuls le ski alpin et le snowboard sont importés ; le reste "
    "n’est pas enregistré. Si vous supprimez une séance chez Polar, sa journée reste ici jusqu’à ce que vous la "
    "supprimiez ici. Une journée que vous avez supprimée sur Strava peut venir de Polar si elle s’y trouve encore. "
    "Autres services",
)
POLAR_DISCONNECTED = (
    "You choose whether the days imported from there are deleted too. You can also do that later in the new app's "
    "settings. Disconnecting Polar deletes the connection and tokens here. You choose whether the days imported "
    "from there are deleted too. You can also do that later in the new app's settings. To withdraw the access at "
    "Polar too, use your Polar account.",
    "Du wählst, ob die von dort importierten Tage auch gelöscht werden. Das kannst du auch später in den "
    "Einstellungen der neuen App tun. Das Trennen von Polar löscht hier die Verbindung und die Tokens. Du wählst, "
    "ob die von dort importierten Tage auch gelöscht werden. Das kannst du auch später in den Einstellungen der "
    "neuen App tun. Um den Zugriff auch bei Polar zu entziehen, verwende dein Polar-Konto.",
    "Vous choisissez si les journées importées de là sont supprimées aussi. Vous pouvez aussi le faire plus tard "
    "dans les réglages de la nouvelle application. Déconnecter Polar supprime ici la connexion et les jetons. Vous "
    "choisissez si les journées importées de là sont supprimées aussi. Vous pouvez aussi le faire plus tard dans "
    "les réglages de la nouvelle application. Pour retirer aussi l’accès chez Polar, utilisez votre compte Polar.",
)
WE = (r"\b(we|us|our)\b", r"\b(wir|uns|unser\w*)\b", r"\b(nous|notre|nos)\b")
WORDS = (810, 860, 1010)


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hosts = set()
        self.headings = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "link"):
            attrs = dict(attrs)
            host = urlparse(attrs.get("src") or attrs.get("href") or "").hostname
            if host:
                self.hosts.add(host)
        elif re.fullmatch(r"h[1-6]", tag):
            self.headings.append(int(tag[1]))


@override_settings(**DEFAULT_TILES, **SWITCHES_OFF)
class PrivacyPageTests(TestCase):
    language = "en"

    def setUp(self):
        self.enterContext(live_languages("de,fr"))

    def said(self, texts):
        """The one of ``texts`` in this language, with plain spaces as in ``text``."""
        return " ".join(texts[KNOWN.index(self.language)].split())

    def get(self):
        name = "privacy_policy" if self.language == "en" else f"{self.language}:privacy_policy"
        response = self.client.get(reverse(name))
        self.assertContains(response, f'<html lang="{self.language}"')
        return response.content.decode()

    def article(self, html=None):
        return re.search(r'<article id="privacy-text".*?</article>', html or self.get(), re.S).group(0)

    def text(self):
        return " ".join(strip_tags(self.article()).split())

    def parse(self, html):
        page = _Page()
        page.feed(html)
        return page

    def test_every_external_host_is_named(self):
        """The hosts of the old pages. This page itself loads nothing from any of them."""
        hosts = self.parse(old_page()).hosts
        self.assertIn("unpkg.com", hosts)
        self.assertEqual(hosts - HOST_NAMES.keys(), set())
        text = self.text()
        for name in HOST_NAMES.values():
            with self.subTest(name):
                self.assertIn(name, text)
        self.assertEqual(self.parse(self.get()).hosts - {"testserver"}, set())

    def test_date_is_fixed(self):
        self.assertIn(self.said(DATE), self.text())

    def test_what_the_download_leaves_out(self):
        self.assertIn(self.said(DOWNLOAD), self.text())

    def test_how_long_a_prepared_download_is_kept(self):
        self.assertIn(self.said(PREPARED), self.text())

    def test_what_is_kept_of_a_deleted_day(self):
        self.assertIn(self.said(DELETED_DAY), self.text())

    def test_what_happens_to_an_activity_deleted_or_made_private_on_strava(self):
        self.assertIn(self.said(GONE_ON_STRAVA), self.text())
        self.assertNotIn("stay until you delete them", self.text())

    def test_private_activities_come_only_if_switched_on(self):
        self.assertIn(self.said(PRIVATE), self.text())
        self.assertNotIn("does not request access", self.text())

    def test_bulk_import_sentence_follows_the_setting(self):
        self.assertNotIn(self.said(EXPORT), self.text())
        with override_settings(BULK_IMPORT_ENABLED=True):
            text = self.text()
        self.assertIn(self.said(BULK), text)
        self.assertIn(self.said(DATE), text)

    def test_error_report_sentence_and_date_follow_the_setting(self):
        sentence = self.said(ERROR_REPORTS)
        self.assertNotIn(sentence, self.text())
        with override_settings(ERROR_REPORT_EMAIL="owner@example.com"):
            text = self.text()
        self.assertIn(f"{self.said(MAIL_SERVICE)} {sentence}", text)
        self.assertIn(self.said(DATE), text)

    def test_polar_is_named_only_with_both_settings(self):
        for switched in (NO_POLAR, {**POLAR, "POLAR_CLIENT_SECRET": ""}, {**POLAR, "POLAR_CLIENT_ID": ""}):
            with self.subTest(switched), override_settings(**switched):
                self.assertNotIn("polar", self.get().lower())
        with override_settings(**POLAR):
            html = self.get()
            text = self.text()
        for part in (POLAR_STORED, POLAR_SECTION, POLAR_DISCONNECTED):
            self.assertIn(self.said(part), text)
        for value in POLAR.values():
            self.assertNotIn(value, html)

    def test_only_the_old_app_loads_files_from_elsewhere(self):
        self.assertIn(self.said(OLD_APP), self.text())

    def test_feedback_is_stated(self):
        text = self.text()
        self.assertIn(self.said(MAIL_SERVICE), text)
        self.assertIn(self.said(WHAT_STAYS), text)

    def test_storage_in_the_browser_is_stated(self):
        self.assertIn(self.said(BROWSER), self.text())

    def test_usage_counting_is_stated(self):
        self.assertIn(self.said(COUNTING), self.text())

    def test_default_tiles_are_openstreetmap(self):
        self.assertIn(f'{self.said(TILES_FROM)} <a href="{OSM_POLICY}">OpenStreetMap</a>.', self.article())

    def test_other_tile_hosts_are_named_without_key_or_url(self):
        for url, key, host in [
            ("https://{s}.tiles.example.com/{z}/{x}/{y}.png", "", "tiles.example.com"),
            ("https://{s}-t.example.com/{z}/{x}/{y}.png", "", "t.example.com"),
            ("https://tiles-{s}.example.com/{z}/{x}/{y}.png", "", "tiles.example.com"),
            ("https://maps.example.net/{z}/{x}/{y}.png?key={apikey}", "tile-key-123", "maps.example.net"),
            ("https://maps.example.net/{z}/{x}/{y}.png?key=literal-key-456", "", "maps.example.net"),
            ("https://notopenstreetmap.org/{z}/{x}/{y}.png", "", "notopenstreetmap.org"),
        ]:
            with self.subTest(url), override_settings(MAP_TILE_URL=url, MAP_TILE_API_KEY=key):
                article = self.article()
                self.assertIn(f"{self.said(TILES_FROM)} {host}.", article)
                self.assertNotIn(OSM_POLICY, article)
                for secret in ("tile-key-123", "literal-key-456", "{s}", "{z}"):
                    self.assertNotIn(secret, article)

    def test_missing_key_falls_back_to_openstreetmap(self):
        with override_settings(MAP_TILE_URL="https://maps.example.net/{z}/{x}/{y}.png?key={apikey}"):
            article = self.article()
        self.assertIn(OSM_POLICY, article)
        self.assertNotIn("maps.example.net", article)

    def test_turnstile_follows_the_settings(self):
        self.assertNotIn("Turnstile", self.text())
        with override_settings(**TURNSTILE):
            self.assertIn(self.said(SIGN_UP), self.text())

    def test_payment_follows_the_premium_switch(self):
        for sentence in ("Buy Me a Coffee", self.said(PAYMENT_NUMBER)):
            self.assertNotIn(sentence, self.text())
            with override_settings(PREMIUM_ENABLED=True):
                self.assertIn(sentence, self.text())
        with override_settings(PREMIUM_ENABLED=True):
            self.assertNotIn("premium", self.text().lower())

    @override_settings(UNVERIFIED_USER_RETENTION_DAYS=12)
    def test_retention_days(self):
        self.assertIn(f"{self.said(RETENTION)} {self.said(NOT_MEMBERS)}", self.text())

    @override_settings(**SWITCHES_ON)
    def test_short_and_impersonal(self):
        text = self.text()
        self.assertIsNone(re.search(self.said(WE), text, re.I))
        self.assertLessEqual(len(text.split()), WORDS[KNOWN.index(self.language)])

    def test_headings_signed_out_and_in(self):
        user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=user, profile_confirmed=True)
        for signed_in in (False, True):
            with self.subTest(signed_in=signed_in):
                if signed_in:
                    self.client.force_login(user)
                levels = self.parse(self.get()).headings
                self.assertEqual(levels.count(1), 1)
                for previous, level in zip(levels, levels[1:]):
                    self.assertLessEqual(level, previous + 1, levels)


class GermanPrivacyPageTests(PrivacyPageTests):
    language = "de"


class FrenchPrivacyPageTests(PrivacyPageTests):
    language = "fr"
