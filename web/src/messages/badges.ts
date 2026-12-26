import { translator } from ".";
import { app } from "./en/app";
import { badges } from "./en/badges";

// The texts of the badges, loaded with the screens that show them and not with the app
export const { t, tn } = translator({ ...app, ...badges });
