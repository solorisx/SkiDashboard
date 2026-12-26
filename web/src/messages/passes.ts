import { translator } from ".";
import { app } from "./en/app";
import { passes } from "./en/passes";

// The texts of the Passes screens, loaded with them and not with the app
export const { t, tn } = translator({ ...app, ...passes });
