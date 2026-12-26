import { translator } from ".";
import { app } from "./en/app";
import { season } from "./en/season";

// The texts of the season's page, loaded with it and not with the app
export const { t, tn } = translator({ ...app, ...season });
