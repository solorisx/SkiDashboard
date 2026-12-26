import { translator } from ".";
import { app } from "./en/app";
import { offline } from "./en/offline";

// Loaded with the line and not with the app
export const { t } = translator({ ...app, ...offline });
