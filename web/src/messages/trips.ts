import { translator } from ".";
import { en } from "./en";

// The texts of the trips' screens, loaded with them and not with the app
export const { t, tn } = translator({
  ...en,
  "trips.intro": "Ski days with at most one day off in between.",
  "trips.only": "Trips {count}",
  "trips.all": "With single days {count}",
  "trips.days.one": "day",
  "trips.days.other": "days",
  "trips.empty": "No trip yet",
  "trips.emptyText": "Two ski days with at most one day off between them become a trip here, by themselves.",
  "trip.one": "Trip",
  "trip.notFound": "This trip doesn't exist.",
  "trip.skiDays": "Ski days",
  "trip.best": "Most, on {date}",
  "trip.metres": "{metres} m",
  "trip.days": "Days",
  "trip.rename": "Rename the trip",
  "trip.name": "Name of the trip",
  "trip.save": "Save",
  "trip.saving": "Saving…",
  "trip.cancel": "Cancel",
  "trip.automatic": "Use the automatic name",
  "trip.automaticName": "“{name}”",
  "trip.saved": "Name saved",
  "trip.empty": "Enter a name.",
  "trip.tooLong": "Use at most {count} characters.",
  "trip.refused": "This name can't be used. Change it and try again.",
  "trip.offline": "The name wasn't saved. Check your connection and try again.",
  "trip.failed": "The name couldn't be saved. Try again.",
} as const);
