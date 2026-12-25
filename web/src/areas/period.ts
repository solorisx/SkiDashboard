import { formatDate } from "../format";
import { t } from "../messages";

/** `""` is all time, `"this"` the running season, else the label of another, as `2024-2025`. */
export type Period = string;

/** What `?season=` asks for. Anything that isn't a season's label is all time. */
export function periodOf(asked: string | null, current?: string): Period {
  if (asked === "this") return "this";
  const found = /^((?:19|20)\d\d)-(\d{4})$/.exec(asked ?? "");
  if (!found || Number(found[2]) !== Number(found[1]) + 1) return "";
  return asked === current ? "this" : found[0];
}

export const isPast = (period: Period) => period !== "" && period !== "this";

/** The label the server takes: `""` for all time, and while the running season isn't known yet. */
export const labelOf = (period: Period, current?: string) => (period === "this" ? (current ?? "") : period);

export const searchOf = (period: Period) => (period ? `?season=${period}` : "");

/** "2024/25" */
export const short = (season: string) => `${season.slice(0, 4)}/${season.slice(7)}`;

/** "this season" or "in 2024/25", inside a sentence. */
export const when = (period: Period) => (period === "this" ? t("when.thisSeason") : t("when.season", { season: short(period) }));

/** When a line was first ridden, as the period says it. */
export function firstRidden(period: Period, day: string) {
  const date = formatDate(day, "UTC");
  if (!isPast(period)) return t(period ? "area.firstSeason" : "area.first", { date });
  return t("area.firstPast", { season: short(period), date });
}
