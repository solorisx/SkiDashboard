import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router";

import { meQuery } from "../api/me";
import { type TicketDays, ticketDaysQuery } from "../api/passes";
import { Failed, Heading, Loading, Page } from "../app/ui";
import { SeasonSwitch } from "../areas/SeasonSwitch";
import { formatDate, formatNumber } from "../format";
import { t, tn } from "../messages/passes";
import { atLeastTotals, card, missingText, money, Note, totalsText } from "./PassesPage";
import { list, TicketRow } from "./PassPage";
import { useTicketEditor } from "./PriceForm";

/** The day tickets in large figures, one line per currency. */
function Sum(found: TicketDays) {
  const { days, totals, unpriced_days } = found;
  const atLeast = atLeastTotals(found);
  return (
    <section data-card className={card}>
      {totals.map((total) => (
        <p key={total.currency} data-total className="text-[length:max(1rem,min(1.5rem,8vw))] leading-tight font-extrabold tracking-tight tabular-nums">
          {atLeast ? t("passes.atLeast", { amount: money(total) }) : money(total)}
        </p>
      ))}
      <p className="pt-1 text-sm text-text-secondary">
        {[
          tn("passes.days", days.length, { count: formatNumber(days.length) }),
          unpriced_days ? missingText(unpriced_days) : "",
        ]
          .filter(Boolean)
          .join(" · ")}
      </p>
    </section>
  );
}

/** The new totals in one sentence, as said after a price. */
function totalText(found: TicketDays) {
  const { totals, unpriced_days } = found;
  const amount = totalsText(totals);
  return [
    totals.length ? t(atLeastTotals(found) ? "price.atLeast" : "passes.inTickets", { amount }) : "",
    unpriced_days ? missingText(unpriced_days) : "",
  ]
    .filter(Boolean)
    .join(", ");
}

function Found({ found, thisSeason }: { found: TicketDays; thisSeason: boolean }) {
  const { days, days_without_area } = found;
  const editor = useTicketEditor();
  const prices = { editor, days, summary: () => totalText(found) };
  return (
    <>
      {days.length > 0 ? (
        <>
          <Sum {...found} />
          <ul className={`mt-3 ${list}`}>
            {days.map((day) => (
              <TicketRow key={day.date} day={day} date={formatDate(day.date, "UTC")} prices={prices} />
            ))}
          </ul>
        </>
      ) : (
        <Note>
          <p>{t(thisSeason ? "without.noneSeason" : "without.none")}</p>
        </Note>
      )}
      {days_without_area > 0 && (
        <p className="pt-3 text-sm text-text-muted">
          {tn("without.noArea", days_without_area, { count: formatNumber(days_without_area) })}
        </p>
      )}
    </>
  );
}

export function TicketDaysPage() {
  const [params, setParams] = useSearchParams();
  const thisSeason = params.get("season") !== "all";
  // Loaded before any screen shows
  const current = useQuery(meQuery).data?.current_season;
  const query = useQuery({ ...ticketDaysQuery(thisSeason ? (current ?? "") : ""), enabled: current !== undefined });
  return (
    <Page>
      <Heading title={t("without.title")} className="text-2xl leading-tight font-bold">
        {t("without.title")}
      </Heading>
      <p className="pb-3 text-sm text-text-muted">{t("without.intro")}</p>
      <div className="flex">
        <SeasonSwitch
          thisSeason={thisSeason}
          // Replaced, so that Back leaves the page
          onChange={(chosen) => setParams(chosen ? {} : { season: "all" }, { replace: true, preventScrollReset: true })}
        />
      </div>
      {query.data ? (
        <Found key={String(thisSeason)} found={query.data} thisSeason={thisSeason} />
      ) : query.isError ? (
        <Failed error={query.error} retry={() => void query.refetch()} texts={{}} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}
