import { translator } from ".";
import { app } from "./en/app";
import { trips } from "./en/trips";

// The texts of the trips' screens, loaded with them and not with the app
export const { t, tn } = translator({ ...app, ...trips });
