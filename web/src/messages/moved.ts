import { translator } from ".";

// The note on where an old page went, loaded with the areas screens and not with the app
export const { t } = translator({
  "moved.statistics": "The old statistics pages are not part of the new app. Look here instead:",
  "moved.season": "Your season",
  "moved.most": "Most ridden",
  "moved.close": "Close",
} as const);
