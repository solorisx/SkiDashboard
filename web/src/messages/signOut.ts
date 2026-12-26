import { translator } from ".";
import { app } from "./en/app";
import { signOut } from "./en/signOut";

// Loaded with these screens and not with the app
export const { t, tn } = translator({ ...app, ...signOut });
