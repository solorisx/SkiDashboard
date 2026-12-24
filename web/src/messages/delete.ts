import { translator } from ".";
import { en } from "./en";

// The texts of what can be done with a day, loaded with it and not with the app
export const { t } = translator({
  ...en,
  "delete.picture": "Save as picture",
  "delete.pictureOffline": "You're offline. The picture needs a signal.",
  "delete.open": "Delete this day",
  "delete.title": "Delete {date}?",
  "delete.text": "Its lifts and pistes no longer count.",
  "delete.strava":
    "It stays on Strava and isn't imported again. You can restore it under Settings, Deleted days, without the name you gave it or rides you corrected.",
  "delete.file":
    "A file you added it from is deleted too. Add the file again to bring the day back, without the name you gave it or rides you corrected.",
  "delete.yes": "Delete day",
  "delete.no": "Keep it",
  "delete.deleting": "Deleting…",
  "delete.failed": "Couldn't be deleted. Try again.",
});
