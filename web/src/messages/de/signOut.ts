import type { signOut as english } from "../en/signOut";
import type { Texts } from "../types";

export const signOut: Texts<typeof english> = {
  "signOut.question":
    "Slopelog ist nicht erreichbar. Auf diesem Gerät abmelden? Was hier gespeichert ist, wird in jedem Tab gelöscht, auch Dateien, die noch nicht gesendet wurden.",
  "signOut.unsent.one": "{count} Datei wurde nicht gesendet. Sie geht verloren.",
  "signOut.unsent.other": "{count} Dateien wurden nicht gesendet. Sie gehen verloren.",
  "signOut.stay": "Angemeldet bleiben",
  "signOut.impossible": "Zum Abmelden brauchst du Empfang.",
  "signedOut.title": "Du bist auf diesem Gerät abgemeldet",
  "signedOut.text":
    "Was Slopelog hier gespeichert hatte, ist gelöscht. Die Skitage in deinem Konto sind sicher. Deine Sitzung endet, wenn Slopelog hier das nächste Mal mit Empfang geöffnet wird.",
  "signedOut.noAnswer": "Slopelog ist nicht erreichbar.",
};
