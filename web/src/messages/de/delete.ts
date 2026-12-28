import type { remove as english } from "../en/delete";
import type { Texts } from "../types";

export const remove: Texts<typeof english> = {
  "delete.picture": "Als Bild speichern",
  "delete.pictureOffline": "Du bist offline. Für das Bild braucht es Empfang.",
  "delete.open": "Diesen Tag löschen",
  "delete.title": "{date} löschen?",
  "delete.text": "Die Bahnen und Pisten dieses Tages zählen dann nicht mehr.",
  "delete.polar": "Bei Polar bleibt der Tag, und er wird nicht wieder importiert. Dateien, die du dafür hinzugefügt hast, werden auch gelöscht. Um ihn zurückzuholen, stell ihn in den Einstellungen unter «Gelöschte Tage» wieder her. Der Name, den du ihm gegeben hast, und Fahrten, die du korrigiert hast, kommen nicht zurück.",
  "delete.strava":
    "Auf Strava bleibt der Tag, und er wird nicht wieder importiert. Dateien, die du dafür hinzugefügt hast, werden auch gelöscht. Um ihn zurückzuholen, stell ihn in den Einstellungen unter «Gelöschte Tage» wieder her und füge solche Dateien nochmals hinzu. Der Name, den du ihm gegeben hast, und Fahrten, die du korrigiert hast, kommen nicht zurück.",
  "delete.file":
    "Dateien, die du dafür hinzugefügt hast, werden auch gelöscht. Um den Tag zurückzuholen, füge die Datei nochmals hinzu. Wird sie abgelehnt, stell zuerst den Tag in den Einstellungen unter «Gelöschte Tage» wieder her. Der Name, den du ihm gegeben hast, und Fahrten, die du korrigiert hast, kommen nicht zurück.",
  "delete.yes": "Tag löschen",
  "delete.no": "Behalten",
  "delete.deleting": "Wird gelöscht…",
  "delete.failed": "Konnte nicht gelöscht werden. Versuch es nochmals.",
  "delete.busy": "Deine Tage werden gerade aktualisiert. Versuch es gleich nochmals.",
};
