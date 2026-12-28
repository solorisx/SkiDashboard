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
export const RANK: Record<Reason, number> = {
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
/** Found and stored, but left out of the list on the day's page. */
const UNLISTED = new Set<Reason | null>(["unnamed", "short"]);

/** An outline of an area, no line down: the rules leave it out, and its length says nothing. */
export function closed({ coordinates, runs }: Way) {
  if (runs.some(({ reason }) => reason === "area")) return true;
  // The points are rounded to about a metre: a tiny line can seem closed. One with a share is a line, areas have none
  return coordinates.length >= 4 && String(coordinates[0]) === String(coordinates.at(-1)) && !runs.some(({ share }) => share);
}

/** A way with the run that got furthest on it. `reason` is null if it counts, `share` if there is no figure. */
export type Part = { way: Way; run: Run | undefined; reason: Reason | null; share: number | null };
export type Whole = {
  piste: Piste;
  /** All of the below, in this order */
  parts: Part[];
  /** Missed by a rule, the largest share first */
  missed: Part[];
  /** Ridden, but not in the day's list */
  unlisted: Part[];
  counted: Part[];
  /** No run was near */
  far: Part[];
  areas: Part[];
  /** The one that got furthest: its reason is the piste's */
  best: Part;
  /** Its first run with the reason of the best; "" without a run */
  first: string;
  /** Of its lines; 0 if it has only areas */
  metres: number;
};

function partOf(piste: Piste, way: Way): Part {
  const run = way.runs.toSorted((a, b) => rank(b.reason) - rank(a.reason) || (b.share ?? 0) - (a.share ?? 0))[0];
  // Without a run the answer has no reason for the way. The piste's is that of its furthest way: if even that one can
  // never count, neither can this
  const own = run ? run.reason : NEVER.has(piste.reason) || !piste.ways.some(({ runs }) => runs.length) ? piste.reason : "no_run";
  const reason = own === "no_run" && closed(way) ? "area" : own;
  // The rules take no share of an area: theirs is always 0
  return { way, run, reason, share: closed(way) ? null : (run?.share ?? null) };
}

/** The largest share first, what can never count last. */
const byShare = (a: Part, b: Part) =>
  Number(NEVER.has(a.reason)) - Number(NEVER.has(b.reason)) || (b.share ?? -1) - (a.share ?? -1) || rank(b.reason) - rank(a.reason) || a.way.id - b.way.id;
const byTime = (a: Part, b: Part) => (a.run?.started_at ?? "").localeCompare(b.run?.started_at ?? "") || a.way.id - b.way.id;

const isArea = ({ way, reason }: Part) => NEVER.has(reason) && closed(way);

export function wholeOf(piste: Piste): Whole {
  const all = piste.ways.map((way) => partOf(piste, way));
  const areas = all.filter(isArea);
  const lines = all.filter((part) => !isArea(part));
  const near = lines.filter(({ run }) => run);
  const counted = near.filter(({ reason }) => !reason).toSorted(byTime);
  const unlisted = near.filter(({ reason }) => UNLISTED.has(reason)).toSorted(byTime);
  const missed = near.filter(({ reason }) => reason && !UNLISTED.has(reason)).toSorted(byShare);
  const best = (near.length ? near : all).reduce((a, b) => (rank(b.reason) - rank(a.reason) || (b.share ?? 0) - (a.share ?? 0) || b.way.metres - a.way.metres) > 0 ? b : a);
  const first = piste.ways.flatMap(({ runs }) => runs.filter(({ reason }) => reason === best.reason).map((run) => run.started_at)).toSorted()[0] ?? "";
  const metres = all.reduce((sum, { way }) => sum + (closed(way) ? 0 : way.metres), 0);
  // Of a piste with no line that a run was near, all parts are listed
  const groups = near.length
    ? { missed, unlisted, counted, far: lines.filter(({ run }) => !run), areas }
    : { missed: all.toSorted(byShare), unlisted, counted, far: [], areas: [] };
  return { piste, parts: Object.values(groups).flat(), ...groups, best, first, metres };
}

const byFirst = (a: Whole, b: Whole) => a.first.localeCompare(b.first) || a.best.way.id - b.best.way.id;

/** The three lists: what a rule missed, the largest share first; what was ridden but isn't in the day's list; what counts. */
export function listsOf(pistes: Piste[]) {
  const wholes = pistes.map(wholeOf);
  return {
    missed: wholes.filter(({ piste }) => !piste.counted && !UNLISTED.has(piste.reason)).toSorted((a, b) => byShare(a.best, b.best)),
    unlisted: wholes.filter(({ piste }) => !piste.counted && UNLISTED.has(piste.reason)).toSorted(byFirst),
    counted: wholes.filter(({ piste }) => piste.counted).toSorted(byFirst),
  };
}
export type Lists = ReturnType<typeof listsOf>;
export const inOrder = ({ missed, unlisted, counted }: Lists) => [...missed, ...unlisted, ...counted];

const RIDDEN = new Set<Reason | null>(["share", "crossed", "beside"]);
/** What the page opens with: the first that was ridden and yet doesn't count. */
export const firstOf = (lists: Lists) => lists.missed.find(({ piste }) => RIDDEN.has(piste.reason)) ?? inOrder(lists)[0];

/** Rounded down: 79.6 % must not read as the 80 % it needs. `up` where a figure has to be over its limit. */
export const percent = (share: number, up = false) =>
  t("why.percent", { share: up ? Math.ceil(share * 100 - 1e-9) : Math.floor(share * 100 + 1e-9) });

/** The own name and number of a way; "" without. */
export const ownName = ({ name, ref }: Way) => [name, ref].filter(Boolean).join(" · ");

/** Whether the way that took the place is one of the same piste, and the name of its piste if that has one. */
function other(run: Run | undefined, whole: Whole, lists: Lists) {
  const id = run?.beside?.way;
  const found = inOrder(lists).find(({ parts }) => parts.some(({ way }) => way.id === id));
  return { same: found === whole, name: found && (found.piste.name ?? found.piste.ref ?? found.piste.place) ? pisteName(found.piste) : null };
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
  const { reason, share, way } = part;
  if (reason === "unnamed" || reason === "short") {
    // Unnamed ones are left out for their length, or as they are a connection, freeride or the like
    const why = t(reason === "unnamed" && way.metres <= limits.counted_metres ? "why.because.unnamedShort" : `why.because.${reason}`);
    return share === null ? t("why.riddenPlain", { why }) : t("why.ridden", { share: percent(share), why });
  }
  if (reason) return t(reason === "area" ? "why.notChecked" : "why.not", { why: reasonText(part, whole, lists, limits) });
  // One that was added by hand counts with any share, or none
  if (share === null || share < limits.share) return t("why.countedPlain");
  return t("why.countedShare", { share: percent(share), limit: percent(limits.share) });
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
