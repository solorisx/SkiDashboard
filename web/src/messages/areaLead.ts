import { translator } from ".";

// The opening sentence of Areas, loaded with the areas and not with the app
export const { t, tn } = translator({
  "lead.all": "All of {area} ridden",
  "lead.left.one": "Only {count} left to ride in {area}",
  "lead.left.other": "Only {count} left to ride in {area}",
  "lead.areas.one": "You have skied in {count} area",
  "lead.areas.other": "You have skied in {count} areas",
  "lead.areasPast.one": "You skied in {count} area",
  "lead.areasPast.other": "You skied in {count} areas",
} as const);
