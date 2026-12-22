import { t, tn } from "../messages";

/** "3 new pistes, 1 new lift", or "" */
export function newText({ lifts, pistes }: { lifts: number; pistes: number }): string {
  const parts = [];
  if (pistes) parts.push(tn("new.pistes", pistes));
  if (lifts) parts.push(tn("new.lifts", lifts));
  return parts.join(t("list.separator"));
}
