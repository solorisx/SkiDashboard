import type { areaLead as english } from "../en/areaLead";
import type { Texts } from "../types";

export const areaLead: Texts<typeof english> = {
  // The area comes first: "à", "dans" or "au" depends on its name
  "lead.all": "{area} : tout est parcouru",
  "lead.all.this": "{area} : tout est parcouru cette saison",
  "lead.all.season": "{area} : tout a été parcouru en {season}",
  "lead.left.one": "{area} : plus que {count} à parcourir",
  "lead.left.other": "{area} : plus que {count} à parcourir",
  "lead.left.this.one": "{area} : plus que {count} à parcourir cette saison",
  "lead.left.this.other": "{area} : plus que {count} à parcourir cette saison",
  "lead.areas.one": "Vous avez skié dans {count} domaine",
  "lead.areas.other": "Vous avez skié dans {count} domaines",
  "lead.areas.this.one": "Vous avez skié dans {count} domaine cette saison",
  "lead.areas.this.other": "Vous avez skié dans {count} domaines cette saison",
  "lead.areasPast.one": "Vous avez skié dans {count} domaine en {season}",
  "lead.areasPast.other": "Vous avez skié dans {count} domaines en {season}",
};
