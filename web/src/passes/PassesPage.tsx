import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { meQuery } from "../api/me";
import { type Money, passesQuery, type SeasonPass } from "../api/passes";
import { TICKET } from "../app/Nav";
import { action, Failed, Heading, link, Loading, Page } from "../app/ui";
import { formatDate, formatNumber } from "../format";
import { t, tn } from "../messages";

/** "CHF 1 206", "CHF 54.44". The text of the API, never calculated with; a minus sign is left to the sentence. */
function money({ amount, currency }: Money) {
  const value = amount.replace(/^-/, "");
  return `${currency}\u00a0${formatNumber(value, /\.0*$|^\d+$/.test(value) ? 0 : 2)}`;
}

const isZero = ({ amount }: Money) => /^-?0*(\.0*)?$/.test(amount);

/** With tickets missing, a sum of them is only a lower bound. */
const sum = (value: Money, atLeast: boolean) => (atLeast ? t("passes.atLeast", { amount: money(value) }) : money(value));

const fullDate = (date: string) => formatDate(date, "UTC");

/** Without the year, unless the pass is long enough for a day of it to come twice. */
function dayIn({ valid_from, valid_until }: SeasonPass, date: string) {
  const aYearLater = `${String(Number(valid_from.slice(0, 4)) + 1).padStart(4, "0")}${valid_from.slice(4)}`;
  return valid_until < aYearLater ? fullDate(date).replace(/ \d+$/, "") : fullDate(date);
}

/** "2025/26", or "2026" for a pass within one year. */
function season({ valid_from, valid_until }: SeasonPass) {
  const [from, until] = [valid_from.slice(0, 4), valid_until.slice(0, 4)];
  return from === until ? from : `${from}/${until.slice(2)}`;
}

function today(timeZone: string) {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" });
  return parts.format(new Date());
}

/** The state says it where it can; only paid off and unpriced passes can be either. */
function hasEnded({ verdict, valid_until }: SeasonPass, now: string) {
  if (verdict.state === "not_paid_off") return true;
  return (verdict.state === "paid_off" || verdict.state === "unpriced") && valid_until < now;
}

function paidOff(pass: SeasonPass) {
  const { paid_off_on, paid_off_day, at_latest } = pass.verdict;
  const date = dayIn(pass, paid_off_on!);
  return at_latest ? t("passes.paidOffBy", { date }) : t("passes.paidOff", { date, day: formatNumber(paid_off_day) });
}

function missing({ verdict }: SeasonPass, ended: boolean) {
  const amount = money(verdict.break_even_ticket!);
  return tn(ended ? "passes.paidIf" : "passes.paysIf", verdict.unpriced_days, { amount });
}

/** No ski day is counted for the pass; days counted for another one may still have been skied. */
function noDays({ verdict }: SeasonPass, ended: boolean) {
  if (verdict.days_on_other_pass) return t(ended ? "passes.noneCounted" : "passes.noneCountedYet");
  return t(ended ? "passes.noDays" : "passes.noDaysYet");
}

/** What a pass that ended came to, in one line. */
function result(pass: SeasonPass) {
  const { state, days, saving } = pass.verdict;
  if (state === "paid_off") return paidOff(pass);
  if (state === "unpriced") return missing(pass, true);
  return days ? tn("passes.moreThanTickets", days, { amount: money(saving!) }) : noDays(pass, true);
}

/** The large line of a current card. */
function headline(pass: SeasonPass) {
  const { state, more_days, cost_per_day } = pass.verdict;
  switch (state) {
    case "paid_off":
      return paidOff(pass);
    case "unpriced":
      return t("passes.aDay", { amount: money(cost_per_day!) });
    case "open":
      // Unknown while the tickets cost nothing
      return more_days === null ? t("passes.notYet") : tn("passes.moreDays", more_days, { count: formatNumber(more_days) });
    case "not_started":
      return t("passes.starts", { date: fullDate(pass.valid_from) });
    default:
      return noDays(pass, false);
  }
}

/** "18 days · CHF 54.44 a day · CHF 226 saved" */
function figures({ verdict }: SeasonPass) {
  const { state, days, cost_per_day, saving, unpriced_days } = verdict;
  if (!days) return "";
  const parts = [tn("passes.days", days, { count: formatNumber(days) })];
  // Without prices the large line says it already
  if (state !== "unpriced") parts.push(t("passes.perDay", { amount: money(cost_per_day!) }));
  if (state === "paid_off" && saving && !isZero(saving)) {
    parts.push(t("passes.saved", { amount: sum(saving, unpriced_days > 0) }));
  }
  return parts.join(" · ");
}

/**
 * The day tickets against the price: filled as far as they reach, with a mark at the price. The widths are a picture;
 * the amounts under it are the API's.
 */
function Bar({ price, tickets, atLeast }: { price: Money; tickets: Money; atLeast: boolean }) {
  const scale = Math.max(Number(price.amount), Number(tickets.amount));
  const width = (value: Money) => `${(Number(value.amount) / scale) * 100}%`;
  return (
    <div className="pt-3">
      <div aria-hidden="true" data-bar className="relative h-4 rounded-full border border-text-faint">
        <span data-fill className="absolute inset-y-0 left-0 rounded-full bg-text-primary" style={{ width: width(tickets) }} />
        <span data-mark className="absolute -inset-y-1 w-1 -translate-x-full rounded-full bg-link" style={{ left: width(price) }} />
      </div>
      <p className="flex flex-wrap justify-between gap-x-3 pt-2 text-xs text-text-muted">
        <span>{t("passes.tickets", { amount: sum(tickets, atLeast) })}</span>
        <span>{t("passes.price", { amount: money(price) })}</span>
      </p>
    </div>
  );
}

const name = (pass: SeasonPass) => pass.name || t("next.aPass");

function Card({ pass }: { pass: SeasonPass }) {
  const { state, tickets, unpriced_days, days_on_other_pass } = pass.verdict;
  const bar = (state === "paid_off" || state === "open") && tickets !== null && !isZero(pass.price);
  const dates = t("passes.dates", { from: fullDate(pass.valid_from), until: fullDate(pass.valid_until) });
  const counted = figures(pass);
  return (
    <section data-card className="mt-3 rounded-xl border border-border bg-bg-card px-4 py-3">
      <h2 className="text-lg leading-tight font-bold">{name(pass)}</h2>
      {/* Without a bar the price stands here */}
      <p className="text-xs text-text-muted">{bar ? dates : `${dates} · ${t("passes.price", { amount: money(pass.price) })}`}</p>
      <p data-verdict className="pt-2 text-2xl leading-tight font-extrabold tracking-tight">
        {headline(pass)}
      </p>
      {state === "unpriced" && <p className="pt-1 text-sm font-semibold">{missing(pass, false)}</p>}
      {bar && <Bar price={pass.price} tickets={tickets} atLeast={unpriced_days > 0} />}
      {counted && <p className="pt-2 text-sm text-text-secondary tabular-nums">{counted}</p>}
      {days_on_other_pass > 0 && (
        <p className="pt-1 text-sm text-text-muted">{tn("passes.elsewhere", days_on_other_pass, { count: formatNumber(days_on_other_pass) })}</p>
      )}
    </section>
  );
}

function Earlier({ passes }: { passes: SeasonPass[] }) {
  return (
    <>
      <h2 className="pt-5 pb-1.5 font-semibold text-text-secondary">{t("passes.earlier")}</h2>
      <ul data-earlier className="rounded-xl border border-border bg-bg-card">
        {passes.map((pass) => (
          <li key={pass.id} className="border-b border-border px-4 py-2 last:border-0">
            <p className="flex flex-wrap justify-between gap-x-3">
              <span className="min-w-0 leading-tight font-bold">{name(pass)}</span>
              <span className="text-sm text-text-muted tabular-nums">{season(pass)}</span>
            </p>
            <p className="text-sm text-text-secondary">{result(pass)}</p>
          </li>
        ))}
      </ul>
    </>
  );
}

function Note({ children }: { children: ReactNode }) {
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

function Passes({ passes, timeZone }: { passes: SeasonPass[]; timeZone: string }) {
  if (!passes.length) {
    return (
      <Note>
        <p className="pb-3">{t("passes.empty")}</p>
        <a className={`${action} py-2`} href="/cost/">
          {t("passes.change")}
        </a>
      </Note>
    );
  }
  const now = today(timeZone);
  const current = passes.filter((pass) => !hasEnded(pass, now));
  const earlier = passes.filter((pass) => hasEnded(pass, now));
  return (
    <>
      {current.map((pass) => (
        <Card key={pass.id} pass={pass} />
      ))}
      {!current.length && (
        <Note>
          <p>{t("passes.noCurrent")}</p>
        </Note>
      )}
      {earlier.length > 0 && <Earlier passes={earlier} />}
      <a className={`${link} mt-4`} href="/cost/">
        {t("passes.change")}
      </a>
    </>
  );
}

export function PassesPage() {
  const passes = useQuery(passesQuery);
  // Loaded before any screen shows
  const timeZone = useQuery(meQuery).data?.time_zone;
  return (
    <Page>
      <Heading title={t("passes.title")} className="text-2xl font-bold">
        {t("passes.title")}
      </Heading>
      <p className="text-sm text-text-muted">{t("passes.intro")}</p>
      {passes.data && timeZone ? (
        <Passes passes={passes.data} timeZone={timeZone} />
      ) : passes.isError ? (
        <Failed error={passes.error} retry={() => void passes.refetch()} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}
