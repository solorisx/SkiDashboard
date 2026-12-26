import { translator } from ".";
import { app } from "./en/app";
import { feedback } from "./en/feedback";

// The texts of the feedback screen, loaded with it and not with the app
export const { t } = translator({ ...app, ...feedback });
