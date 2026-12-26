import { translator } from ".";
import { areaLead } from "./en/areaLead";

// The opening sentence of Areas, loaded with the areas and not with the app
export const { t, tn } = translator(areaLead);
