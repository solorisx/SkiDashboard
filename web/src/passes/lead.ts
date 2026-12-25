import type { Money, SeasonPass, TicketDays } from "../api/passes";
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

/** What the passes saved together, added up in whole cents; `null` across currencies and when it is nothing. */
function saved(passes: SeasonPass[]): Money | null {
  const savings = passes.flatMap((pass) => pass.verdict.saving ?? []);
  const currency = savings[0]?.currency;
  if (!currency || savings.some((saving) => saving.currency !== currency)) return null;
  const cents = savings.reduce((sum, { amount }) => sum + Math.round(Number(amount) * 100), 0);
  return cents > 0 ? { amount: (cents / 100).toFixed(2), currency } : null;
}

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
  if (!current.length) {
    if (!tickets || tickets.totals.every(isZero)) return null;
    const amount = totalsText(tickets.totals);
    const what = atLeastTotals(tickets) ? t("passes.atLeast", { amount }) : amount;
    return { text: t("lead.tickets", { amount: what }), withoutPass: true };
  }
  const used = current.filter(inUse);
  if (!used.length) return { text: tn("lead.waiting", current.length) };

  if (used.every((pass) => pass.verdict.state === "paid_off")) {
    if (used.length === 1) return { text: t("lead.paidOff", { pass: name(used[0]!) }) };
    const sum = saved(used);
    if (!sum) return { text: t("lead.allPaidOff") };
    const amount = money(sum);
    const atLeast = used.some((pass) => lowerBound(pass.verdict));
    return { text: t("lead.saved", { amount: atLeast ? t("passes.atLeast", { amount }) : amount }) };
  }
  const [next] = used.filter((pass) => pass.verdict.state === "open").toSorted(openFirst);
  if (next) return { text: t(used.length === 1 ? "lead.onItsWay" : "lead.next", { pass: name(next) }) };
  if (used.some((pass) => pass.verdict.state === "unpriced")) return { text: tn("lead.unpriced", used.length) };
  return null;
}
