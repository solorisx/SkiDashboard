import { translator } from ".";
import { en } from "./en";

// The texts of the settings screen, loaded with it and not with the app
export const { t } = translator({
  ...en,
  "settings.season": "Seasons and dates",
  "settings.seasonStart": "Your season starts on",
  "settings.day": "Day",
  "settings.month": "Month",
  "settings.zone": "Time zone",
  "settings.now": "Now it is {time}",
  "settings.lifts": "Lifts that count",
  "settings.liftsText": "Types you leave out don't count as lifts to ride.",
  "settings.mails": "Mails",
  "settings.mailsText": "Saved as soon as you tap.",
  "settings.summary": "After each new ski day",
  "settings.newsletter": "News, at most 4 a year",
  "settings.more": "More settings",
  "settings.moreLink": "Strava, theme and account in the current app",
  "settings.save": "Save",
  "settings.saving": "Saving…",
  "settings.saved": "Saved. Your figures are being counted again, which can take a minute.",
  "settings.offline": "Not saved. Check your connection and try again.",
  "settings.failed": "Not saved. Something went wrong on our side. Try again.",
  "settings.refused": "Not saved. This wasn't accepted. Reload the page and try again.",
  "settings.unknown": "Slopelog can't be reached, so it isn't known whether this was saved. Check your connection.",
  "settings.noSuchDay": "This day doesn't exist every year.",
  "settings.unknownZone": "This time zone can't be chosen.",
  "settings.unknownLift": "A lift type here can't be chosen any more. Reload the page.",
} as const);
