import { translator } from ".";
import { app } from "./en/app";
import { settings } from "./en/settings";
import { strava } from "./en/strava";

// The texts of the settings screen, loaded with it and not with the app
export const { t, tn } = translator({ ...app, ...strava, ...settings });
