"""The few sentences that Django itself puts into the new client's page and worker, by language (core/languages.py).

They stand in HTML as they are: no "<" and no "&" in them.
"""

SHELL_TEXTS = {
    "en": {
        "slow": (
            "Slopelog is taking longer than usual to start. If nothing happens, this browser may be too old: "
            "Slopelog needs JavaScript and a recent version."
        ),
        "failed": "Slopelog couldn't load. Check your connection.",
        "again": "Try again",
        "old_app": "Open the old app",
    },
    "de": {
        "slow": (
            "Slopelog braucht länger als sonst zum Starten. Wenn nichts passiert, ist dieser Browser vielleicht zu alt: "
            "Slopelog braucht JavaScript und eine aktuelle Version."
        ),
        "failed": "Slopelog konnte nicht geladen werden. Prüfe deine Verbindung.",
        "again": "Nochmals versuchen",
        "old_app": "Alte App öffnen",
    },
    "fr": {
        "slow": (
            "Slopelog met plus de temps que d’habitude à démarrer. Si rien ne se passe, ce navigateur est peut-être "
            "trop ancien\u00a0: Slopelog a besoin de JavaScript et d’une version récente."
        ),
        "failed": "Slopelog n’a pas pu se charger. Vérifiez votre connexion.",
        "again": "Réessayer",
        "old_app": "Ouvrir l’ancienne app",
    },
}
