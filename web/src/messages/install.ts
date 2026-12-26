import { translator } from ".";
import { app } from "./en/app";
import { install } from "./en/install";

// The texts of installing, loaded with the card and the row and not with the app
export const { t } = translator({ ...app, ...install });
