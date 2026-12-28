import { translator } from ".";
import { app } from "./en/app";
import { polar } from "./en/polar";
import { strava } from "./en/strava";

// The texts about Polar, loaded with its card and its page and not with the app
export const { t } = translator({ ...app, ...strava, ...polar });
