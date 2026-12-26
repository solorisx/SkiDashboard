import type { areaLead as english } from "../en/areaLead";
import type { Texts } from "../types";

// The name comes first: "in" needs another article for each area ("in der Aletsch Arena", "in den 4 Vallées")
export const areaLead: Texts<typeof english> = {
  "lead.all": "{area}: alles gefahren",
  "lead.all.this": "{area}: diese Saison alles gefahren",
  "lead.all.season": "{area}: in der Saison {season} alles gefahren",
  "lead.left.one": "{area}: nur noch {count} offen",
  "lead.left.other": "{area}: nur noch {count} offen",
  "lead.left.this.one": "{area}: diese Saison nur noch {count} offen",
  "lead.left.this.other": "{area}: diese Saison nur noch {count} offen",
  "lead.areas.one": "Du bist in {count} Gebiet gefahren",
  "lead.areas.other": "Du bist in {count} Gebieten gefahren",
  "lead.areas.this.one": "Du bist diese Saison in {count} Gebiet gefahren",
  "lead.areas.this.other": "Du bist diese Saison in {count} Gebieten gefahren",
  "lead.areasPast.one": "Du bist in der Saison {season} in {count} Gebiet gefahren",
  "lead.areasPast.other": "Du bist in der Saison {season} in {count} Gebieten gefahren",
};
