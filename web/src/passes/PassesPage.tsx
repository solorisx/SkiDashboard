import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link } from "react-router";

import { meQuery } from "../api/me";
import { type Money, passesQuery, type SeasonPass, type TicketDays, ticketDaysQuery } from "../api/passes";
import { TICKET } from "../app/Nav";
import { Lead } from "../app/look";
import { action, columns, Failed, Heading, link, Loading, Page } from "../app/ui";
import { formatAmount, formatDate, formatNumber } from "../format";
import { LANGUAGE } from "../messages/language";
import { t, tn } from "../messages/passes";
import { inOrder, passLead } from "./lead";

function figure({ amount }: Money, language = LANGUAGE) {
  const value = amount.replace(/^-/, "");
  return formatAmount(value, /\.0*$|^\d+$/.test(value) ? 0 : 2, language);
}

/** "CHF 1 206", "CHF 54.44". The text of the API, never calculated with; a minus sign is left to the sentence. */
export const money = (value: Money, language = LANGUAGE) => `${value.currency}\u00a0${figure(value, language)}`;

/** A day ticket: "CHF 65 to 89" where the highest price is told too. */
export const priceText = (lowest: Money, highest: Money | null) =>
  highest ? t("price.range", { amount: money(lowest), high: figure(highest) }) : money(lowest);

export const isZero = ({ amount }: Money) => /^-?0*(\.0*)?$/.test(amount);

/** With tickets missing or counted at the lowest price of a range, a sum of them is only a lower bound. */
export const lowerBound = ({ unpriced_days, from_lowest }: SeasonPass["verdict"]) => unpriced_days > 0 || from_lowest;

export const fullDate = (date: string) => formatDate(date, "UTC");

/** Without the year, unless the pass is long enough for a day of it to come twice. */
export function dayIn({ valid_from, valid_until }: SeasonPass, date: string) {
  const aYearLater = `${String(Number(valid_from.slice(0, 4)) + 1).padStart(4, "0")}${valid_from.slice(4)}`;
  return valid_until < aYearLater ? fullDate(date).replace(/ \d+$/, "") : fullDate(date);
}

/** "2025/26", or "2026" for a pass within one year. */
function season({ valid_from, valid_until }: SeasonPass) {
  const [from, until] = [valid_from.slice(0, 4), valid_until.slice(0, 4)];
  return from === until ? from : `${from}/${until.slice(2)}`;
}

export function today(timeZone: string) {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" });
  return parts.format(new Date());
}

/** The state says it where it can; only paid off and unpriced passes can be either. */
export function hasEnded({ verdict, valid_until }: SeasonPass, now: string) {
  if (verdict.state === "not_paid_off") return true;
  return (verdict.state === "paid_off" || verdict.state === "unpriced") && valid_until < now;
}

function paidOff(pass: SeasonPass) {
  const { paid_off_on, paid_off_day, at_latest } = pass.verdict;
  const date = dayIn(pass, paid_off_on!);
  return at_latest ? t("passes.paidOffBy", { date }) : t("passes.paidOff", { date, day: formatNumber(paid_off_day) });
}

export function missing({ verdict }: SeasonPass, ended: boolean) {
  const amount = money(verdict.break_even_ticket!);
  return tn(ended ? "passes.paidIf" : "passes.paysIf", verdict.unpriced_days, { amount });
}

/** No ski day is counted for the pass; days counted for another one may still have been skied. */
function noDays({ verdict }: SeasonPass, ended: boolean) {
  if (verdict.days_on_other_pass) return t(ended ? "passes.noneCounted" : "passes.noneCountedYet");
  return t(ended ? "passes.noDays" : "passes.noDaysYet");
}

/** What a pass that ended came to, in one line. */
export function result(pass: SeasonPass) {
  const { state, days, saving, from_lowest } = pass.verdict;
  if (state === "paid_off") return paidOff(pass);
  if (state === "unpriced") return missing(pass, true);
  const more = from_lowest ? "passes.upToMoreThanTickets" : "passes.moreThanTickets";
  return days ? tn(more, days, { amount: money(saving!) }) : noDays(pass, true);
}

/** The large line of a current card. */
export function headline(pass: SeasonPass) {
  const { state, more_days, cost_per_day, from_lowest } = pass.verdict;
  switch (state) {
    case "paid_off":
      return paidOff(pass);
    case "unpriced":
      return t("passes.aDay", { amount: money(cost_per_day!) });
    case "open":
      // Unknown while the tickets cost nothing
      return more_days === null
        ? t("passes.notYet")
        : tn(from_lowest ? "passes.atMostDays" : "passes.moreDays", more_days, { count: formatNumber(more_days) });
    case "not_started":
      return t("passes.starts", { date: fullDate(pass.valid_from) });
    default:
      return noDays(pass, false);
  }
}

/** "18 days · CHF 54.44 a day · CHF 226 saved" */
export function figures({ verdict }: SeasonPass) {
  const { state, days, cost_per_day, saving } = verdict;
  if (!days) return "";
  const parts = [tn("passes.days", days, { count: formatNumber(days) })];
  // Without prices the large line says it already
  if (state !== "unpriced") parts.push(t("passes.perDay", { amount: money(cost_per_day!) }));
  if (state === "paid_off" && saving && !isZero(saving)) {
    parts.push(t(lowerBound(verdict) ? "passes.saved.atLeast" : "passes.saved", { amount: money(saving) }));
  }
  return parts.join(" · ");
}

/**
 * The day tickets against the price: filled as far as they reach, with a mark at the price. The widths are a picture;
 * the amounts under it are the API's.
 */
export function Bar({ price, tickets, atLeast }: { price: Money; tickets: Money; atLeast: boolean }) {
  const scale = Math.max(Number(price.amount), Number(tickets.amount));
  const width = (value: Money) => `${(Number(value.amount) / scale) * 100}%`;
  return (
    <div className="pt-3">
      <div aria-hidden="true" data-bar className="relative h-4 rounded-full border border-text-faint">
        <span data-fill className="absolute inset-y-0 left-0 rounded-full bg-ridden" style={{ width: width(tickets) }} />
        <span data-mark className="absolute -inset-y-1 w-1 -translate-x-full rounded-full bg-text-primary ring-2 ring-bg-card" style={{ left: width(price) }} />
      </div>
      <p className="flex flex-wrap justify-between gap-x-3 pt-2 text-xs text-text-muted">
        <span>{t(atLeast ? "passes.tickets.atLeast" : "passes.tickets", { amount: money(tickets) })}</span>
        <span>{t("passes.price", { amount: money(price) })}</span>
      </p>
    </div>
  );
}

export const name = (pass: SeasonPass) => pass.name || t("next.aPass");

/** Says that a tap leads on. */
export function Chevron() {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 shrink-0 fill-none stroke-current stroke-2 text-link" strokeLinecap="round" strokeLinejoin="round">
      <path d="m9 5 7 7-7 7" />
    </svg>
  );
}

/** A pass whose card can show the tickets against the price. */
const hasBar = ({ price, verdict }: SeasonPass) =>
  ["paid_off", "open", "not_paid_off"].includes(verdict.state) && verdict.tickets !== null && !isZero(price);

/** The large line, the bar and the figures. An ended pass speaks of the past. */
export function Verdict({ pass, ended, quiet }: { pass: SeasonPass; ended: boolean; quiet?: boolean }) {
  const { state, tickets } = pass.verdict;
  const counted = figures(pass);
  return (
    <>
      {/* The verdict is large; a pass that has none yet says so in the size of text */}
      <p data-verdict className={`pt-2 leading-tight text-balance ${quiet ? "font-semibold" : "text-[length:max(1rem,min(1.5rem,8vw))] font-extrabold tracking-tight"}`}>
        {ended ? result(pass) : headline(pass)}
      </p>
      {state === "unpriced" && !ended && <p className="pt-1 text-sm font-semibold">{missing(pass, false)}</p>}
      {hasBar(pass) && <Bar price={pass.price} tickets={tickets!} atLeast={lowerBound(pass.verdict)} />}
      {counted && <p className="pt-2 text-sm text-text-secondary tabular-nums">{counted}</p>}
    </>
  );
}

export const datesOf = (pass: SeasonPass) =>
  t("passes.dates", { from: fullDate(pass.valid_from), until: fullDate(pass.valid_until) });

/** The whole card is the link; its name is what a screen reader hears. */
export const card = "relative mt-3 block rounded-xl border border-border bg-bg-card px-[min(1rem,4vw)] py-3";
const stretched =
  "after:absolute after:inset-0 after:rounded-xl focus-visible:outline-hidden focus-visible:after:outline-2 focus-visible:after:-outline-offset-2 focus-visible:after:outline-link";

function PassLink({ pass }: { pass: SeasonPass }) {
  return (
    <Link to={`/passes/${pass.id}`} state={{ fromTab: true }} className={stretched}>
      {name(pass)}
    </Link>
  );
}

function Card({ pass }: { pass: SeasonPass }) {
  const { days_on_other_pass } = pass.verdict;
  return (
    <section data-card className={card}>
      <h2 className="flex items-start justify-between gap-3 text-lg leading-tight font-bold">
        <span className="min-w-0">
          <PassLink pass={pass} />
        </span>
        <Chevron />
      </h2>
      {/* Without a bar the price stands here */}
      <p className="text-xs text-text-muted">
        {hasBar(pass) ? datesOf(pass) : `${datesOf(pass)} · ${t("passes.price", { amount: money(pass.price) })}`}
      </p>
      <Verdict pass={pass} ended={false} quiet={!pass.verdict.days} />
      {days_on_other_pass > 0 && (
        <p className="pt-1 text-sm text-text-muted">{tn("passes.elsewhere", days_on_other_pass, { count: formatNumber(days_on_other_pass) })}</p>
      )}
    </section>
  );
}

/** "CHF 268 and EUR 60"; currencies are never added up. */
export function totalsText(totals: Money[]) {
  const amounts = totals.map((total) => money(total));
  const last = amounts.pop() ?? "";
  return amounts.length ? t("list.and", { first: amounts.join(t("list.separator")), second: last }) : last;
}

export const missingText = (count: number) => tn("passes.missing", count, { count: formatNumber(count) });

/** Whether the totals are a lower bound: a price is missing, or a counted one is the lowest of a range. */
export const atLeastTotals = ({ days, unpriced_days }: TicketDays) =>
  unpriced_days > 0 || days.some((day) => day.ticket_high);

/** "4 days, CHF 268 in day tickets"; a sum can be a lower bound. */
function withoutText(found: TicketDays) {
  const { days, totals, unpriced_days } = found;
  const parts = [tn("passes.days", days.length, { count: formatNumber(days.length) })];
  if (totals.length) {
    const amount = totalsText(totals);
    parts.push(t(atLeastTotals(found) ? "passes.atLeast" : "passes.inTickets", { amount }));
  }
  if (unpriced_days) parts.push(missingText(unpriced_days));
  return parts.join(", ");
}

/** The days of this season that cost a ticket; nothing when there is none. `short` where the sentence above says the cost. */
function Without({ season: label, short }: { season: string; short?: boolean }) {
  const without = useQuery(ticketDaysQuery(label));
  if (!without.data) {
    return without.isError ? (
      <p className="flex flex-wrap items-center gap-x-3 pt-3 text-sm text-text-muted">
        {t("passes.withoutFailed")}
        <button type="button" className={link} onClick={() => void without.refetch()}>
          {t("app.retry")}
        </button>
      </p>
    ) : null;
  }
  if (!without.data.days.length) return null;
  return (
    <Link to="/passes/without" data-without className={`${card} focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link`}>
      {/* The sign goes below where large text leaves too little room beside the words */}
      <span className="flex flex-wrap items-center justify-between gap-x-3">
        <span className="min-w-0 flex-1 basis-40 font-semibold">{t("passes.without", {
            what: short ? tn("passes.days", without.data.days.length, { count: formatNumber(without.data.days.length) }) : withoutText(without.data),
          })}</span>
        <Chevron />
      </span>
    </Link>
  );
}

function WayIn({ to, title, ...mark }: { to: string; title: string } & Record<`data-${string}`, boolean>) {
  return (
    <Link to={to} {...mark} className={`${card} focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link`}>
      <span className="flex flex-wrap items-center justify-between gap-x-3">
        <span className="min-w-0 flex-1 basis-40 font-semibold">{title}</span>
        <Chevron />
      </span>
    </Link>
  );
}

/**
 * The ways to the comparisons: looking back for the newest season that has listed prices and ski days, ahead while
 * next season has prices and there are days to start from.
 */
function Compare({ season: label }: { season: string }) {
  const found = useQuery(ticketDaysQuery(label)).data;
  return (
    <>
      {found?.compare_season && (
        <WayIn to={`/passes/compare?season=${found.compare_season}`} title={t("compare.title")} data-compare />
      )}
      {found?.next_season && <WayIn to="/passes/next" title={t("plan.title")} data-next />}
    </>
  );
}

function Earlier({ passes }: { passes: SeasonPass[] }) {
  return (
    <>
      <h2 className="pt-5 pb-1.5 font-semibold text-text-secondary">{t("passes.earlier")}</h2>
      <ul data-earlier className="rounded-xl border border-border bg-bg-card">
        {passes.map((pass) => (
          <li key={pass.id} className="relative border-b border-border px-4 py-2 last:border-0">
            <p className="flex flex-wrap justify-between gap-x-3">
              <span className="min-w-0 leading-tight font-bold">
                <PassLink pass={pass} />
              </span>
              <span className="text-sm text-text-muted tabular-nums">{season(pass)}</span>
            </p>
            <p className="text-sm text-text-secondary">{result(pass)}</p>
          </li>
        ))}
      </ul>
    </>
  );
}

export function Note({ children }: { children: ReactNode }) {
  return (
    <div data-note className="mt-3 flex flex-wrap gap-3 rounded-xl border border-border bg-bg-card p-4">
      <svg aria-hidden="true" viewBox="0 0 24 24" className="size-6 shrink-0 fill-none stroke-current stroke-2 text-text-muted" strokeLinecap="round" strokeLinejoin="round">
        <path d={TICKET} />
      </svg>
      {/* Below the sign where large text leaves too little room beside it */}
      <div className="min-w-0 flex-1 basis-40">{children}</div>
    </div>
  );
}

/** That the entry before in the history is this tab: leaving a form goes back to it. */
const FROM_TAB = { fromTab: true };

const add = (
  <Link to="/passes/new" state={FROM_TAB} className={`${action} py-2`}>
    {t("pass.add")}
  </Link>
);

function Passes({ passes, now, current: thisSeason, short }: { passes: SeasonPass[]; now: string; current: string; short: boolean }) {
  if (!passes.length) {
    return (
      <>
        <Note>
          <p className="pb-3">{t("passes.empty")}</p>
          {add}
        </Note>
        <Without season={thisSeason} short={short} />
        <Compare season={thisSeason} />
      </>
    );
  }
  const current = inOrder(passes.filter((pass) => !hasEnded(pass, now)));
  const earlier = passes.filter((pass) => hasEnded(pass, now));
  const running = (
    <>
      {current.map((pass) => (
        <Card key={pass.id} pass={pass} />
      ))}
      {!current.length && (
        <Note>
          <p>{t("passes.noCurrent")}</p>
        </Note>
      )}
      <Without season={thisSeason} short={short} />
      <Compare season={thisSeason} />
      <div className="pt-3">{add}</div>
    </>
  );
  if (!earlier.length) return running;
  return (
    <div className={columns.equal}>
      <div>{running}</div>
      <div>
        <Earlier passes={earlier} />
      </div>
    </div>
  );
}

export function PassesPage() {
  const passes = useQuery(passesQuery);
  // Loaded before any screen shows
  const me = useQuery(meQuery).data;
  const tickets = useQuery({ ...ticketDaysQuery(me?.current_season ?? ""), enabled: me !== undefined });
  const now = me ? today(me.time_zone) : "";
  const lead = passes.data && me ? passLead(passes.data, now, tickets.data) : null;
  // Room for the sentence while what it is made of is on its way, so that nothing below moves
  const loading = passes.data
    ? !passes.data.some((pass) => !hasEnded(pass, now)) && !tickets.isFetched && tickets.failureCount === 0
    : !passes.isError;
  return (
    <Page wide={!!passes.data?.some((pass) => hasEnded(pass, now))}>
      <Lead>
        <Heading title={t("passes.title")} className="text-base font-semibold text-text-muted">
          {t("passes.title")}
        </Heading>
        {(lead || loading) && (
          <p data-lead className={`box-content min-h-[1lh] py-1 ${lead ? "" : "max-sm:min-h-[2lh]"} text-[length:max(1rem,min(1.75rem,9vw))] leading-tight font-extrabold tracking-tight text-balance wrap-break-word hyphens-auto`}>
            {lead?.text}
          </p>
        )}
        {!lead?.withoutPass && <p className="text-sm text-text-muted">{t("passes.intro")}</p>}
      </Lead>
      {/* The first card stands on the band's edge; what is only words starts below it */}
      <div className={passes.data && me ? "max-sm:-mt-8" : "max-sm:pt-5"}>
        {passes.data && me ? (
          <Passes passes={passes.data} now={now} current={me.current_season} short={lead?.withoutPass === true} />
        ) : passes.isError ? (
          <Failed error={passes.error} retry={() => void passes.refetch()} />
        ) : (
          <Loading />
        )}
      </div>
    </Page>
  );
}
