import type { offline as english } from "../en/offline";
import type { Texts } from "../types";

export const offline: Texts<typeof english> = {
  "offline.offline": "Hors ligne",
  "offline.waiting": "Connexion à Slopelog…",
  "offline.server": "Slopelog est injoignable",
  "offline.from": "données de {time}",
  "offline.fromDay": "données du {day}, {time}",
  "offline.only": "Affichage : {age}",
};
