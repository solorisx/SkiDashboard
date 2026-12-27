/** The answer of the server as the page shows it: per whole piste its parts, one per way of the map. */
import type { PisteCheck } from "../api/days";
import { distance } from "../fix/LiftPicker";
import { formatNumber } from "../format";
import { pisteName } from "../lines/signs";
import { t } from "../messages/whyNot";

export type Limits = PisteCheck["limits"];
export type Piste = PisteCheck["pistes"][number];
export type Way = Piste["ways"][number];
export type Run = Way["runs"][number];
export type Reason = NonNullable<Run["reason"]>;

/** How far a run got before the rule stopped it: the order of `REASONS` in activities/piste_check.py. */
const RANK: Record<Reason, number> = {
  type: 0,
  not_then: 1,
  area: 2,
  no_run: 3,
  share: 4,
  crossed: 5,
  redrawn: 6,
  beside: 7,
  removed: 8,
  short: 9,
  unnamed: 10,
  would_count: 11,
};
const rank = (reason: Reason | null) => (reason ? RANK[reason] : 12);
/** No run can count for these: they stand below what was ridden. */
const NEVER = new Set<Reason | null>(["type", "not_then", "area"]);

/** A way with the run that got furthest on it. `reason` is null if it counts, `share` if there is no figure. */
export type Part = { way: Way; run: Run | undefined; reason: Reason | null; share: number | null };
export type Whole = {
  piste: Piste;
  /** Not counted, the largest share first; then the counted ones; then those that no run was near */
  parts: Part[];
  missed: Part[];
  counted: Part[];
  far: Part[];
  /** The one that got furthest: its reason is the piste's */
  best: Part;
  metres: number;
};

function partOf(piste: Piste, way: Way): Part {
  const run = way.runs.toSorted((a, b) => rank(b.reason) - rank(a.reason) || (b.share ?? 0) - (a.share ?? 0))[0];
  // Without a run the answer has no reason for the way; the piste's is one only if none of its ways has a run
  const reason = run ? run.reason : piste.ways.some(({ runs }) => runs.length) ? "no_run" : piste.reason;
  // The rules take no share of an area: theirs is always 0
  return { way, run, reason, share: reason === "area" ? null : (run?.share ?? null) };
}

/** The largest share first, what can never count last. */
const byShare = (a: Part, b: Part) =>
  Number(NEVER.has(a.reason)) - Number(NEVER.has(b.reason)) || (b.share ?? -1) - (a.share ?? -1) || rank(b.reason) - rank(a.reason) || a.way.id - b.way.id;
const byTime = (a: Part, b: Part) => (a.run?.started_at ?? "").localeCompare(b.run?.started_at ?? "") || a.way.id - b.way.id;

export function wholeOf(piste: Piste): Whole {
  const all = piste.ways.map((way) => partOf(piste, way));
  const near = all.filter(({ run }) => run);
  const counted = near.filter(({ reason }) => !reason).toSorted(byTime);
  // Of a piste that no run was near, all parts are listed
  const missed = (near.length ? near.filter(({ reason }) => reason) : all).toSorted(byShare);
  const far = near.length ? all.filter(({ run }) => !run) : [];
  const best = all.reduce((a, b) => (rank(b.reason) - rank(a.reason) || (b.share ?? 0) - (a.share ?? 0) || b.way.metres - a.way.metres) > 0 ? b : a);
  return { piste, parts: [...missed, ...counted, ...far], missed, counted, far, best, metres: all.reduce((sum, { way }) => sum + way.metres, 0) };
}

/** The two lists: what isn't counted, the largest share first, and what is, in the order of the day. */
export function listsOf(pistes: Piste[]) {
  const wholes = pistes.map(wholeOf);
  return {
    missed: wholes.filter(({ piste }) => !piste.counted).toSorted((a, b) => byShare(a.best, b.best)),
    counted: wholes.filter(({ piste }) => piste.counted).toSorted((a, b) => byTime(a.best, b.best)),
  };
}
export type Lists = ReturnType<typeof listsOf>;

const RIDDEN = new Set<Reason | null>(["share", "crossed", "beside"]);
/** What the page opens with: the first that was ridden and yet doesn't count. */
export const firstOf = ({ missed, counted }: Lists) => missed.find(({ piste }) => RIDDEN.has(piste.reason)) ?? missed[0] ?? counted[0];

/** Rounded down: 79.6 % must not read as the 80 % it needs. `up` where a figure has to be over its limit. */
export const percent = (share: number, up = false) =>
  t("why.percent", { share: up ? Math.ceil(share * 100 - 1e-9) : Math.floor(share * 100 + 1e-9) });

/** The own name and number of a way; "" without. */
export const ownName = ({ name, ref }: Way) => [name, ref].filter(Boolean).join(" · ");

/** Whether the way that took the place is one of the same piste, and the name of its piste if that has one. */
function other(run: Run | undefined, whole: Whole, lists: Lists) {
  const id = run?.beside?.way;
  const found = [...lists.missed, ...lists.counted].find(({ parts }) => parts.some(({ way }) => way.id === id));
  return { same: found === whole, name: found && (found.piste.name ?? found.piste.ref) ? pisteName(found.piste) : null };
}

/** Why it isn't counted, in a few words. `short`: in a list, where the share stands beside it. */
export function reasonText({ reason, share, run }: Part, whole: Whole, lists: Lists, limits: Limits, short = false) {
  if (!reason) return "";
  if (reason === "share") {
    const limit = percent(limits.share);
    return short ? t("why.needed", { limit }) : t("why.share", { share: percent(share ?? 0), limit });
  }
  if (reason === "beside") {
    const { same, name } = other(run, whole, lists);
    return same ? t("why.besidePart") : name ? t("why.beside", { name }) : t("why.besideOther");
  }
  return t(`why.${reason}`);
}

/** The card's sentence. */
export function sentence(part: Part, whole: Whole, lists: Lists, limits: Limits) {
  if (part.reason) return t("why.not", { why: reasonText(part, whole, lists, limits) });
  // One that was added by hand counts with any share, or none
  if (part.share === null || part.share < limits.share) return t("why.countedPlain");
  return t("why.countedShare", { share: percent(part.share), limit: percent(limits.share) });
}

/** What it means, or whether it was bad luck. Nothing for what counts. */
export function hint({ reason, way }: Part, limits: Limits) {
  if (!reason) return "";
  if (reason === "share") {
    const within = { metres: distance(100), share: percent(way.within_100) };
    if (way.together >= limits.share) return t("why.hint.together");
    return way.within_100 >= limits.share ? t("why.hint.within", within) : t("why.hint.apart", within);
  }
  return t(`why.hint.${reason}`, {
    descent: distance(limits.run_descent),
    minutes: formatNumber(limits.gap_seconds / 60),
    connection: distance(limits.short_connection_metres),
    metres: distance({ beside: limits.nearer_metres, short: limits.short_metres, unnamed: limits.counted_metres }[reason as string] ?? 0),
  });
}

export type Figure = { label: string; value: string; aside?: string };

/** The figures the rules went by, each with what it needs, then how near all runs of the day were. */
export function figures(part: Part, whole: Whole, lists: Lists, limits: Limits): Figure[] {
  const { run, reason, share, way } = part;
  const found: Figure[] = [];
  const add = (label: string, value: string, aside?: string) => found.push({ label, value, ...(aside && { aside }) });
  if (share !== null) add(t("why.fig.within", { metres: distance(limits.metres) }), percent(share), t("why.needs", { limit: percent(limits.share) }));
  if (run?.along != null) add(t("why.fig.along"), percent(run.along, true), t("why.needsOver", { limit: percent(limits.along) }));
  const beside = run?.beside;
  if (beside && reason === "redrawn") add(t("why.fig.overlap"), percent(beside.overlap), t("why.enough", { limit: percent(limits.redrawn_overlap) }));
  if (beside?.fitting != null) {
    add(t("why.fig.within", { metres: distance(limits.fitting_metres) }), percent(beside.fitting), t("why.needs", { limit: percent(limits.fitting) }));
  }
  if (beside?.metres != null && beside.its_metres !== null) {
    const { same, name } = other(run, whole, lists);
    add(t("why.fig.toIt"), distance(beside.metres), t("why.usually"));
    add(!same && name ? t("why.fig.toName", { name }) : t("why.fig.toOther"), distance(beside.its_metres), t("why.usually"));
  }
  // Without a run on the day there is nothing to measure from
  if (way.farthest !== null) {
    add(t("why.fig.together"), percent(way.together));
    add(t("why.fig.allWithin", { metres: distance(75) }), percent(way.within_75));
    add(t("why.fig.allWithin", { metres: distance(100) }), percent(way.within_100));
    add(t("why.fig.farthest"), distance(way.farthest));
  }
  return found;
}
