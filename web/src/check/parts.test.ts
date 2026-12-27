import { expect, test } from "vitest";

import { t } from "../messages/whyNot";
import { eachReason, limits, piste, ridden, run, unnamedArea, way } from "./fixtures";
import { figures, firstOf, hint, listsOf, type Part, percent, type Piste, sentence, type Way, type Whole, wholeOf } from "./parts";

const only = (one: Way, change: Partial<Piste> = {}) => {
  const lists = listsOf([piste("Fictive Run", [one], { reason: one.runs[0]?.reason ?? null, ...change })]);
  const whole = (lists.missed[0] ?? lists.counted[0])!;
  return { lists, whole, part: whole.best };
};
/** The sentence, the hint and the figures as "label: value aside". */
const card = ({ part, whole, lists }: { part: Part; whole: Whole; lists: ReturnType<typeof listsOf> }, by = limits) => ({
  says: sentence(part, whole, lists, by),
  hint: hint(part, by),
  figures: figures(part, whole, lists, by).map(({ label, value, aside }) => [`${label}: ${value}`, aside].filter(Boolean).join(" ")),
});

/** The card of the piste with this reason among all of them. */
const of = (reason: string | null) => {
  const lists = listsOf(eachReason().pistes);
  const whole = [...lists.missed, ...lists.counted].find((one) => one.piste.reason === reason)!;
  return card({ part: whole.best, whole, lists });
};

const ALL = ["All runs of the day together: 100 %", "All runs, within 75 m: 100 %", "All runs, within 100 m: 100 %", "Farthest from your runs: 44 m"];
const FULL = ["Within 50 m of this run: 100 % needs 80 %", ...ALL];

test.each([
  ["share", "Not counted: 71 % ridden, 80 % needed", "Not a matter of distance: even within 100 m it is only 74 %.", [
    "Within 50 m of this run: 71 % needs 80 %",
    "All runs of the day together: 71 %",
    "All runs, within 75 m: 72 %",
    "All runs, within 100 m: 74 %",
    "Farthest from your runs: 160 m",
  ]],
  ["beside", "Not counted: you were on Glade beside it", "Of two pistes side by side, a run counts for the nearer one, if it is nearer by at least 10 m.", [
    "Within 50 m of this run: 100 % needs 80 %",
    "Followed along its length: 99 % needs over 50 %",
    "Within 25 m of this run: 14 % needs 50 %",
    "Your distance to it: 38 m usually",
    "Your distance to Glade: 5 m usually",
    ...ALL,
  ]],
  ["redrawn", "Not counted: the map has a newer line for it", "Your run counts for the newer line.", [
    "Within 50 m of this run: 93 % needs 80 %",
    "Followed along its length: 94 % needs over 50 %",
    "Lies on the newer line: 90 % 60 % is enough",
    "All runs of the day together: 93 %",
    "All runs, within 75 m: 94 %",
    "All runs, within 100 m: 96 %",
    "Farthest from your runs: 160 m",
  ]],
  ["crossed", "Not counted: you only crossed it", "A run has to go along a piste, not only across it.", [
    "Within 50 m of this run: 85 % needs 80 %",
    "Followed along its length: 31 % needs over 50 %",
    "All runs of the day together: 85 %",
    "All runs, within 75 m: 86 %",
    "All runs, within 100 m: 88 %",
    "Farthest from your runs: 160 m",
  ]],
  ["type", "Not counted: not a ski piste on the map", "The map has it as something else, such as a sled run, a cross-country trail or freeride.", FULL],
  ["not_then", "Not counted: gone from the map before this day", "Only pistes that were on the map that day can count.", FULL],
  // The rules have no share of an area
  ["area", "Not counted: drawn as an area on the map", "Its line on the map is closed, so it is an area. Only lines can count.", [
    "All runs of the day together: 0 %",
    "All runs, within 75 m: 1 %",
    "All runs, within 100 m: 3 %",
    "Farthest from your runs: 160 m",
  ]],
  ["no_run", "Not counted: no run of yours was near it", "Your track came near it, but not on a run: on a lift, uphill, less than 50 m down, or beside a gap of over 5 min in the recording.", [
    "All runs of the day together: 0 %",
    "All runs, within 75 m: 1 %",
    "All runs, within 100 m: 3 %",
    "Farthest from your runs: 48 m",
  ]],
  ["removed", "Not counted: you removed it by hand", "\"Fix this day\" can add it again.", FULL],
  ["short", "Not counted: only a short piece beside another piste", "Beside another piste of the run, a short piece isn't listed: under 250 m without a name, under 100 m on a connection.", FULL],
  ["unnamed", "Not counted: no name and no number on the map", "Without a name and a number, only a downhill piste of over 100 m is listed.", FULL],
  ["would_count", "Not counted: today it would count", "The map or the rules have changed since this day was analysed.", FULL],
  [null, "Counted: 100 % ridden, 80 % needed", "", ["Within 50 m of this run: 100 % needs 80 %", "Followed along its length: 100 % needs over 50 %", ...ALL]],
])("%s: its sentence, what it means and the figures", (reason, says, means, shown) => {
  expect(of(reason)).toEqual({ says, hint: means, figures: shown });
});

test("every limit in a text is the server's", () => {
  const by = { ...limits, metres: 40, share: 0.7, along: 0.45, fitting_metres: 20, fitting: 0.4, nearer_metres: 12, redrawn_overlap: 0.55, run_descent: 60, gap_seconds: 240, short_metres: 230, short_connection_metres: 90, counted_metres: 110 };
  const lists = listsOf(eachReason().pistes);
  const says = (reason: string) => {
    const whole = lists.missed.find((one) => one.piste.reason === reason)!;
    return JSON.stringify(card({ part: whole.best, whole, lists }, by));
  };
  expect(says("share")).toContain("71 % ridden, 70 % needed");
  expect(says("share")).toContain("Within 40 m of this run: 71 % needs 70 %");
  expect(says("crossed")).toContain("needs over 45 %");
  expect(says("beside")).toContain("Within 20 m of this run: 14 % needs 40 %");
  expect(says("beside")).toContain("at least 12 m");
  expect(says("redrawn")).toContain("55 % is enough");
  expect(says("no_run")).toContain("less than 60 m down, or beside a gap of over 4 min");
  expect(says("short")).toContain("under 230 m without a name, under 90 m on a connection");
  expect(says("unnamed")).toContain("over 110 m");
});

const hintFor = (change: Partial<Way>, by = limits) => hint(only(ridden(1, 0, 0.6, "share", change)).part, by);

test("of the hints on a share the first that fits, by the limit of the answer", () => {
  expect(hintFor({ together: 0.8, within_100: 1 })).toBe(t("why.hint.together"));
  expect(hintFor({ together: 0.79, within_100: 0.8 })).toBe(t("why.hint.within", { metres: "100 m", share: "80 %" }));
  expect(hintFor({ together: 0.6, within_100: 0.79 })).toBe(t("why.hint.apart", { metres: "100 m", share: "79 %" }));
  expect(hintFor({ together: 0.6, within_100: 0.79 }, { ...limits, share: 0.7 })).toBe(t("why.hint.within", { metres: "100 m", share: "79 %" }));
});

test("a rounded figure never seems to reach a limit it missed", () => {
  expect([percent(0.799), percent(0.29), percent(0.8), percent(0.9999), percent(1)]).toEqual(["79 %", "29 %", "80 %", "99 %", "100 %"]);
  // Over 50 %, and not
  expect([percent(0.501, true), percent(0.5, true)]).toEqual(["51 %", "50 %"]);
});

test("added by hand it counts, with a small share or none", () => {
  for (const share of [null, 0.3]) {
    const { part, whole, lists } = only(ridden(1, 0, 0.3, null, {}, { share }), { counted: true });
    expect(sentence(part, whole, lists, limits)).toBe(t("why.countedPlain"));
  }
});

test("of several runs, the one that got furthest speaks", () => {
  const runs = [run("share", { share: 0.7 }), run("share", { share: 0.75 }), run("crossed", { share: 0.82, along: 0.4 }), run("share", { share: 0.1 })];
  expect(only(way(1, { runs })).part.run).toBe(runs[2]);
  expect(only(way(1, { runs: [runs[0]!, runs[1]!] })).part.run).toBe(runs[1]);
});

/** The sentence of way 1. */
const first = (pistes: Piste[]) => {
  const lists = listsOf(pistes);
  const whole = [...lists.missed, ...lists.counted].find(({ parts }) => parts.some((one) => one.way.id === 1))!;
  return sentence(whole.parts.find((one) => one.way.id === 1)!, whole, lists, limits);
};

test("the way beside is another part, a named piste or one without a name", () => {
  const figure = { overlap: 0.9, fitting: 0.2, its_fitting: 0.9, metres: 30, its_metres: 5 };
  const dropped = ridden(1, 0, 1, "beside", {}, { along: 0.9, beside: { way: 2, ...figure } });
  const next = ridden(2, 0, 1, null);
  expect(first([piste("A", [dropped, next], { counted: true, reason: null })])).toBe("Not counted: you were on another part beside it");
  expect(first([piste("A", [dropped], { reason: "beside" }), piste(null, [next], { counted: true })])).toBe("Not counted: you were on another piste beside it");
  expect(first([piste("A", [dropped], { reason: "beside" }), piste(null, [next], { counted: true, ref: "8" })])).toBe("Not counted: you were on Piste 8 beside it");
  // Not in the answer
  expect(first([piste("A", [dropped], { reason: "beside" })])).toBe("Not counted: you were on another piste beside it");
});

test("the largest share first, and what can't count at all last; the first that was ridden is the first choice", () => {
  const lists = listsOf(eachReason().pistes);
  const order = lists.missed.map(({ piste: { reason } }) => reason);
  expect(order.slice(-3).toSorted()).toEqual(["area", "not_then", "type"]);
  const shares = lists.missed.slice(0, -3).map(({ best }) => best.share ?? -1);
  expect(shares).toEqual(shares.toSorted((a, b) => b - a));
  expect(firstOf(lists)?.piste.reason).toBe("beside");
  const none = listsOf(eachReason().pistes.filter(({ reason }) => reason === "type" || reason === "removed"));
  expect(firstOf(none)?.piste.reason).toBe("removed");
  expect(firstOf(listsOf([]))).toBeUndefined();
});

test("a counted piste of 59 parts: what isn't counted first, by share; what no run was near is only a number", () => {
  const whole = wholeOf(unnamedArea().pistes[0]!);
  expect(whole.best.reason).toBeNull();
  expect(whole.parts).toHaveLength(59);
  expect(whole.missed.length + whole.counted.length + whole.far.length).toBe(59);
  expect(whole.far).toHaveLength(6);
  expect(whole.missed.every(({ reason }) => reason === "share")).toBe(true);
  expect(whole.missed[0]!.share).toBe(0.62);
  expect(whole.far[0]!.reason).toBe("no_run");
});

test("a way without a run in a piste that no run was near has the piste's reason, and is listed", () => {
  const whole = wholeOf(piste("Sled Track", [way(1), way(2)], { reason: "type" }));
  expect(whole.missed.map(({ reason }) => reason)).toEqual(["type", "type"]);
  expect(whole.far).toEqual([]);
});
