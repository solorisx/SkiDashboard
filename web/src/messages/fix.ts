import { translator } from ".";
import { app } from "./en/app";
import { fix } from "./en/fix";

// The texts of "Fix this day", loaded with it and not with the app
export const { t, tn } = translator({ ...app, ...fix });
