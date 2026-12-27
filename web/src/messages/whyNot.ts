import { translator } from ".";
import { app } from "./en/app";
import { fix } from "./en/fix";
import { whyNot } from "./en/whyNot";

// The texts of "Why isn't it counted?", loaded with it and not with the app. Its search is that of "Fix this day"
export const { t, tn } = translator({ ...app, ...fix, ...whyNot });
