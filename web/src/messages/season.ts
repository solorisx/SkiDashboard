import { translator } from ".";
import { en } from "./en";

// The texts of the season's page, loaded with it and not with the app
export const { t, tn } = translator({
  ...en,
  "recap.soFar": "So far, until {date}",
  "recap.none": "No ski day in this season.",
  "recap.days.one": "{count} ski day",
  "recap.days.other": "{count} ski days",
  "recap.in.one": "{days} in {count} area",
  "recap.in.other": "{days} in {count} areas",
  "recap.firstOnly": "{summary}, for the first time",
  "recap.firstAll": "{summary}, all of them for the first time",
  "recap.firstSome": "{summary}, {count} of them for the first time",
  "recap.areas": "Areas",
  "recap.firstTime": "First time",
  "recap.areaDays.one": "day",
  "recap.areaDays.other": "days",
  "recap.withoutArea.one": "{count} ski day without a ski area",
  "recap.withoutArea.other": "{count} ski days without a ski area",
  "recap.figures": "The season in figures",
  "recap.liftRides.one": "lift ride",
  "recap.liftRides.other": "lift rides",
  "recap.down": "down",
  "recap.skied": "skied",
  "recap.metres": "{metres} m",
} as const);
