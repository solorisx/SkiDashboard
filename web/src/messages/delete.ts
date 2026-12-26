import { translator } from ".";
import { app } from "./en/app";
import { remove } from "./en/delete";

// The texts of what can be done with a day, loaded with it and not with the app
export const { t } = translator({ ...app, ...remove });
