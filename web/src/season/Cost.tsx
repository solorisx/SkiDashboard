import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";

import { meQuery } from "../api/me";
import { costQuery, passesQuery, type SeasonCost, type SeasonPass } from "../api/passes";
import { link } from "../app/ui";
import { t as words } from "../messages/passes";
import { t, tn } from "../messages/season";
import { Chevron, hasEnded, headline, missing, money, name, result, today, totalsText } from "../passes/PassesPage";

const row = "flex min-h-11 items-center justify-between gap-[min(0.75rem,2vw)] px-[min(1rem,4vw)] py-2 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link";

/** "CHF 41.09 a ski day so far", with "At least" where a day ticket may have cost more */
function aDay({ per_day, from_lowest }: SeasonCost, soFar: boolean) {
  const amount = money(per_day!);
  const line = words("passes.aDay", { amount: from_lowest ? words("price.atLeast", { amount }) : amount });
  return soFar ? t("recap.cost.soFar", { line }) : line;
}

/** "Pass CHF 890 · day tickets CHF 959 for 15 days" */
function partsOf({ passes, tickets, pass_ids, ticket_days, unpriced_days, from_lowest }: SeasonCost) {
  const parts = [];
  if (passes.length) parts.push(tn("recap.cost.passes", pass_ids.length, { amount: totalsText(passes) }));
  if (tickets.length) {
    const sum = totalsText(tickets);
    const amount = from_lowest ? words("passes.atLeast", { amount: sum }) : sum;
    parts.push(tn("recap.cost.tickets", ticket_days - unpriced_days, { amount }));
  }
  const text = parts.join(" · ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function Figure({ cost, soFar }: { cost: SeasonCost; soFar: boolean }) {
  const { per_day, reason, unpriced_days, days_without_area } = cost;
  const parts = partsOf(cost);
  return (
    <div data-cost className="px-[min(1rem,4vw)] py-3">
      {per_day && <p className="text-[length:max(1rem,min(1.5rem,8vw))] leading-tight font-extrabold tracking-tight text-balance">{aDay(cost, soFar)}</p>}
      {parts && <p className={`tabular-nums ${per_day ? "pt-1 text-sm text-text-secondary" : "font-semibold"}`}>{parts}</p>}
      {unpriced_days > 0 && (
        // The days without a pass know this season and all time
        <Link to={soFar ? "/passes/without" : "/passes/without?season=all"} className={link}>
          {tn("recap.cost.unpriced", unpriced_days)}
        </Link>
      )}
      {reason && <p className="pt-1 text-sm text-text-muted">{t(`recap.cost.${reason}`)}</p>}
      {days_without_area > 0 && <p className="pt-1 text-sm text-text-muted">{tn("recap.cost.noArea", days_without_area)}</p>}
    </div>
  );
}

/** A pass with its lines of the Passes tab, or with `unused` that it isn't in the figure. */
function Pass({ pass, unused, now }: { pass: SeasonPass; unused: boolean; now: string }) {
  const ended = hasEnded(pass, now);
  // Without prices only what it takes: the pass's own cost a day would seem to contradict the figure above
  const verdict = () => (pass.verdict.state === "unpriced" ? missing(pass, ended) : ended ? result(pass) : headline(pass));
  return (
    <li className="border-t border-border first:border-0">
      <Link to={`/passes/${pass.id}`} className={row}>
        <span className="min-w-0">
          <span className="block leading-tight font-bold">{name(pass)}</span>
          {unused ? (
            <span className="block text-sm text-text-muted">{t("recap.cost.unused")}</span>
          ) : (
            <span className="block text-sm text-text-secondary">{verdict()}</span>
          )}
        </span>
        <Chevron />
      </Link>
    </li>
  );
}

/**
 * What the ski days of a season cost, and each pass with its verdict. The page doesn't wait for it; without a pass and
 * without a day ticket there is nothing, not even the heading.
 */
export function Cost({ season, soFar }: { season: string; soFar: boolean }) {
  const cost = useQuery(costQuery(season));
  const ids = cost.data ? [...cost.data.pass_ids, ...cost.data.unused_pass_ids] : [];
  // As fresh as the cost beside it
  const passes = useQuery({ ...passesQuery, enabled: ids.length > 0, staleTime: 0 });
  // Loaded before any screen shows
  const me = useQuery(meQuery).data;
  const failed = (!cost.data && cost.isError) || (ids.length > 0 && !passes.data && passes.isError);
  if (!failed) {
    if (!cost.data || !me || (ids.length > 0 && !passes.data)) return null;
    if (!ids.length && !cost.data.ticket_days) return null;
  }
  const retry = () => {
    void cost.refetch();
    if (ids.length) void passes.refetch();
  };
  const data = cost.data;
  // Without either there are only passes that aren't in it
  const figure = data && (data.pass_ids.length > 0 || data.ticket_days > 0);
  const shown = ids.flatMap((id) => passes.data?.find((pass) => pass.id === id) ?? []);
  return (
    <section aria-labelledby="recap-cost">
      <h2 id="recap-cost" className="pt-7 pb-2 text-lg font-bold">
        {t("recap.cost")}
      </h2>
      <div className="rounded-xl border border-border bg-bg-card">
        {failed ? (
          <p className="flex flex-wrap items-center gap-x-3 px-[min(1rem,4vw)] py-2 text-text-muted">
            {t("recap.cost.failed")}
            <button type="button" className={link} onClick={retry}>
              {t("app.retry")}
            </button>
          </p>
        ) : (
          <>
            {figure && <Figure cost={data!} soFar={soFar} />}
            {shown.length > 0 && (
              <ul className={figure ? "border-t border-border" : ""}>
                {shown.map((pass) => (
                  <Pass key={pass.id} pass={pass} unused={data!.unused_pass_ids.includes(pass.id)} now={today(me!.time_zone)} />
                ))}
              </ul>
            )}
          </>
        )}
      </div>
    </section>
  );
}
