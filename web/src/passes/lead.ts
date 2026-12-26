import type { Money, SeasonPass, TicketDays } from "../api/passes";
import { formatNumber } from "../format";
import { t, tn } from "../messages/passes";
import { atLeastTotals, hasEnded, isZero, lowerBound, money, name, totalsText } from "./PassesPage";

/** A ski day is counted for the pass. */
const inUse = ({ verdict }: SeasonPass) => verdict.days > 0;
const moreDays = ({ verdict }: SeasonPass) => verdict.more_days ?? Infinity;
const openFirst = (a: SeasonPass, b: SeasonPass) => (moreDays(a) === moreDays(b) ? 0 : moreDays(a) - moreDays(b));

/** 0 open, 1 unpriced, 2 paid off, 3 without a ski day */
const rank = (pass: SeasonPass) => (inUse(pass) ? ["open", "unpriced", "paid_off"].indexOf(pass.verdict.state) : 3);

/** The cards of the current passes: those in use first, the others as they come. */
export const inOrder = (passes: SeasonPass[]) =>
  passes.toSorted((a, b) => rank(a) - rank(b) || (rank(a) === 0 ? openFirst(a, b) : 0));

/** The pass needs more days than there are from today to its last day, both counted. Unknown days are not too many. */
const outOfTime = (pass: SeasonPass, now: string) =>
  (pass.verdict.more_days ?? 0) > (Date.parse(pass.valid_until) - Date.parse(now)) / 86_400_000 + 1;

/**
 * What the passes saved together, added up in whole cents; `null` across currencies, and unless two or more saved
 * something: a single saving stands on its card already.
 */
function saved(passes: SeasonPass[]): Money | null {
  const savings = passes.flatMap((pass) => pass.verdict.saving ?? []);
  const currency = savings[0]?.currency;
  if (!currency || savings.some((saving) => saving.currency !== currency)) return null;
  const cents = savings.map(({ amount }) => Math.round(Number(amount) * 100)).filter(Boolean);
  if (cents.length < 2) return null;
  return { amount: (cents.reduce((sum, each) => sum + each) / 100).toFixed(2), currency };
}

/** Whole keys, so that a missing one doesn't compile: [the exact sum, a lower bound]. */
const SAVED = {
  all: ["lead.saved", "lead.saved.atLeast"],
  allCurrent: ["lead.savedCurrent", "lead.savedCurrent.atLeast"],
  used: ["lead.usedSaved", "lead.usedSaved.atLeast"],
  usedCurrent: ["lead.usedSavedCurrent", "lead.usedSavedCurrent.atLeast"],
} as const;

/**
 * The one sentence Passes opens with. `withoutPass`: it says what the day tickets cost, for somebody with no current or
 * coming pass. `tickets` are the days without a pass of this season, where they are known.
 */
export function passLead(
  passes: SeasonPass[],
  now: string,
  tickets: TicketDays | undefined,
): { text: string; withoutPass?: true } | null {
  const current = passes.filter((pass) => !hasEnded(pass, now));
  // With earlier passes on the page too, a sentence that counts passes says that it means the current ones
  const earlier = current.length < passes.length;
  if (!current.length) {
    if (!tickets || tickets.totals.every(isZero)) return null;
    const key = atLeastTotals(tickets) ? "lead.tickets.atLeast" : "lead.tickets";
    return { text: t(key, { amount: totalsText(tickets.totals) }), withoutPass: true };
  }
  const used = current.filter(inUse);
  if (!used.length) return { text: tn("lead.waiting", current.length) };

  const paid = used.filter((pass) => pass.verdict.state === "paid_off");
  if (paid.length === used.length) {
    if (used.length === 1) return { text: t("lead.paidOff", { pass: name(used[0]!) }) };
    // Another current pass has no ski day: what is said of the others is not said of it
    const some = used.length < current.length;
    const sum = saved(used);
    if (!sum) {
      if (some) return { text: t(earlier ? "lead.usedPaidOffCurrent" : "lead.usedPaidOff") };
      return { text: t(earlier ? "lead.allPaidOffCurrent" : "lead.allPaidOff") };
    }
    const [exact, atLeast] = SAVED[`${some ? "used" : "all"}${earlier ? "Current" : ""}`];
    const key = used.some((pass) => lowerBound(pass.verdict)) ? atLeast : exact;
    return { text: t(key, { amount: money(sum) }) };
  }
  const open = used.filter((pass) => pass.verdict.state === "open").toSorted(openFirst);
  // Of several, one whose days to go are unknown is never named: it cannot be said to be the next
  const known = used.length === 1 ? open : open.filter((pass) => pass.verdict.more_days !== null);
  if (known.length) {
    const next = known.find((pass) => !outOfTime(pass, now));
    if (next) return { text: t(used.length === 1 ? "lead.onItsWay" : "lead.next", { pass: name(next) }) };
    const [late] = known;
    const { more_days, from_lowest } = late!.verdict;
    // Counted at the lowest price of a range, the days are at most that many
    const key = from_lowest ? "lead.needsAtMost" : "lead.needs";
    return { text: tn(key, more_days!, { pass: name(late!), count: formatNumber(more_days!) }) };
  }
  // None is open with days to tell, so another in use is open or lacks prices: what is known of the rest is said
  if (paid.length === 1) return { text: t("lead.paidOff", { pass: name(paid[0]!) }) };
  if (paid.length) {
    const key = earlier ? "lead.somePaidOffCurrent" : "lead.somePaidOff";
    return { text: t(key, { count: formatNumber(paid.length), total: formatNumber(current.length) }) };
  }
  if (used.some((pass) => pass.verdict.state === "unpriced")) return { text: tn("lead.unpriced", used.length) };
  return null;
}
