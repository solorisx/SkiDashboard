import type { offline as english } from "../en/offline";
import type { Texts } from "../types";

export const offline: Texts<typeof english> = {
  "offline.offline": "Offline",
  "offline.waiting": "Verbindung zu Slopelog…",
  "offline.server": "Slopelog ist nicht erreichbar",
  "offline.from": "Daten von {time}",
  "offline.fromDay": "Daten vom {day}, {time}",
  "offline.only": "Du siehst {age}",
};
