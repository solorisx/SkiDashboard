import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router";

import { meQuery } from "../api/me";
import { type NextComparison, nextSeasonQuery } from "../api/passes";
import { Failed, Heading, link, Loading, Page } from "../app/ui";
import { formatNumber } from "../format";
import { t, tn } from "../messages/passes";
import { box, Counted, heading, inSentence, label, large, Missing, Row, Saved, title, total } from "./ComparePage";
import { card, Note } from "./PassesPage";
import { useTicketEditor } from "./PriceForm";

type Area = NextComparison["areas"][number];

// The server's limits: for one area, and for all that are asked
const AREA_DAYS = 200;
const ALL_DAYS = 250;
/** How long the numbers rest before a new answer is asked for. */
const REST = 400;

function useRested(value: string) {
  const [rested, setRested] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setRested(value), REST);
    return () => clearTimeout(timer);
  }, [value]);
  return rested;
}

/** {area id: days} of the "days" in the address. */
const wantedOf = (params: URLSearchParams) =>
  new Map(params.getAll("days").map((entry) => entry.split(":").map(Number) as [number, number]));

const count = (key: "plan.fromThis" | "plan.fromLast" | "plan.same" | "plan.with" | "plan.counted", n: number) =>
  tn(key, n, { count: formatNumber(n) });

/** The top line: what it says, and before that with how many days. */
function headline(found: NextComparison): { days?: string; says: string } {
  if (found.verdict === "incomplete") {
    return { says: tn("compare.noPrice", found.missing.length, { count: formatNumber(found.missing.length) }) };
  }
  if (found.verdict === "no_days") return { says: t("plan.noDaysSet") };
  const same = found.areas.every((area) => area.wanted === area.days);
  const days = count(same ? "plan.same" : "plan.with", found.days);
  const [first, second] = found.named;
  if (found.verdict === "close") {
    return { days, says: t("plan.close", { first: inSentence(found, first!), second: inSentence(found, second!) }) };
  }
  const what = inSentence(found, first!);
  if (first === null) return { days, says: t("plan.yours", { what }) };
  return { days, says: t("plan.cheapest", { what, amount: total(found.rows[first!]!) }) };
}

/** The top line as one sentence. */
function sentence(found: NextComparison) {
  const { days, says } = headline(found);
  return days ? t("plan.said", { days, says }) : says;
}

function Top({ found, current, pending }: { found: NextComparison; current: string; pending: boolean }) {
  const earlier = found.tickets.filter((area) => area.from_last_season).map((area) => area.name);
  const { days, says } = headline(found);
  return (
    <section data-card data-top className={card}>
      <p className="flex flex-wrap justify-between gap-x-3 text-sm text-text-muted">
        <span>{count(found.basis === current ? "plan.fromThis" : "plan.fromLast", found.basis_days)}</span>
        {pending && <span>{t("plan.updating")}</span>}
      </p>
      <h2 className={large}>
        {/* Small and on its own line: with long names the sentence is high enough */}
        {days && <span className="block text-sm font-semibold tracking-normal">{t("plan.lead", { days })}</span>}
        {says}
      </h2>
      {found.verdict === "incomplete" && <p className="pt-1 text-sm text-text-secondary">{tn("compare.noWinner", found.missing.length)}</p>}
      {earlier.length > 0 && <p className="pt-1 text-sm text-text-secondary">{t("plan.earlier", { names: [...new Set(earlier)].join(", ") })}</p>}
      {found.left_out.length > 0 && (
        <p className="pt-1 text-sm font-semibold">{t("compare.leftOut", { names: found.left_out.join(", ") })}</p>
      )}
    </section>
  );
}

// Sized in px: with large text the two buttons still fit beside each other on a narrow phone
const step =
  "flex size-[44px] shrink-0 items-center justify-center rounded-lg border border-border-strong focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link aria-disabled:border-border aria-disabled:text-text-muted aria-disabled:opacity-60";

function Step({ name, off, onClick, plus = false }: { name: string; off: boolean; onClick: () => void; plus?: boolean }) {
  return (
    // `aria-disabled`, not `disabled`: the focus stays where it is at the end of the range
    <button type="button" aria-label={name} aria-disabled={off} className={step} onClick={() => !off && onClick()}>
      <svg aria-hidden="true" viewBox="0 0 24 24" className="size-[20px] fill-none stroke-current stroke-2" strokeLinecap="round">
        <path d={plus ? "M5 12h14M12 5v14" : "M5 12h14"} />
      </svg>
    </button>
  );
}

type DaysProps = {
  areas: Area[];
  basis: string;
  current: string;
  wanted: Map<number, number>;
  /** While the areas are not those of the basis asked for. */
  stale: boolean;
  change: (wanted: Map<number, number>) => void;
};

function Days({ areas, basis, current, wanted, stale, change }: DaysProps) {
  const asked = [...wanted.values()].reduce((sum, days) => sum + days, 0);
  const set = (area: Area, days: number) => {
    const next = new Map(wanted);
    if (days === area.days) next.delete(area.id);
    else next.set(area.id, days);
    change(next);
  };
  const unchanged = wanted.size === 0;
  return (
    <>
      <h2 className={heading}>{t("plan.days")}</h2>
      <div data-days className={box}>
        <ul>
          {areas.map((area) => {
            const days = wanted.get(area.id) ?? area.days;
            const more = asked - (wanted.get(area.id) ?? 0) + days + 1;
            return (
              <li key={area.id} className="flex flex-wrap items-center justify-between gap-x-3 border-b border-border px-[min(1rem,4vw)] py-2">
                <p className="min-w-0 flex-1 basis-40">
                  <span className="block leading-tight font-bold">{area.name}</span>
                  <span className="block text-sm text-text-muted">
                    {tn("plan.before", area.days, { count: formatNumber(area.days), season: t(basis === current ? "plan.thisSeason" : "plan.lastSeason") })}
                  </span>
                </p>
                <div className="ml-auto flex items-center gap-1">
                  <Step name={t("plan.fewer", { area: area.name })} off={stale || days <= 0} onClick={() => set(area, Math.min(days - 1, AREA_DAYS))} />
                  <span className="min-w-[3ch] text-center text-lg font-bold tabular-nums">
                    <span aria-hidden="true">{formatNumber(days)}</span>
                    <span className="sr-only">{tn("plan.daysIn", days, { count: formatNumber(days), area: area.name })}</span>
                  </span>
                  <Step plus name={t("plan.more", { area: area.name })} off={stale || days >= AREA_DAYS || more > ALL_DAYS} onClick={() => set(area, days + 1)} />
                </div>
              </li>
            );
          })}
        </ul>
        <div className="px-[min(1rem,4vw)]">
          <button
            type="button"
            aria-disabled={unchanged}
            className={`${link} aria-disabled:text-text-muted aria-disabled:no-underline`}
            onClick={() => !unchanged && change(new Map())}
          >
            {t(basis === current ? "plan.asThis" : "plan.asLast")}
          </button>
        </div>
      </div>
    </>
  );
}

function Options({ found }: { found: NextComparison }) {
  const badge = (at: number | null) => {
    if (!found.named.includes(at)) return undefined;
    return t(found.verdict === "close" ? "compare.badgeClose" : "compare.badge");
  };
  const options = found.verdict === "incomplete" ? "compare.unordered" : found.verdict === "no_days" ? "plan.prices" : "compare.options";
  return (
    <>
      {(found.mine || found.mine_left_out) && (
        <>
          <h2 className={heading}>{tn("plan.mine", found.mine?.passes.length ?? 1, { season: label(found.season) })}</h2>
          <div data-mine className={box}>
            {found.mine ? (
              <Row
                ahead
                mine
                row={found.mine}
                badge={badge(null)}
                note={found.mine.unpriced_days && found.verdict !== "incomplete" ? t("compare.mineUnpriced") : undefined}
              />
            ) : (
              <p className="px-[min(1rem,4vw)] py-3">{t("compare.mineLeftOut")}</p>
            )}
          </div>
        </>
      )}
      <h2 className={heading}>{t(options)}</h2>
      <ul data-rows className={box}>
        {found.rows.map((row, at) => (
          <li key={`${at} ${title(row)}`} className="border-b border-border last:border-0">
            <Row ahead row={row} badge={badge(at)} />
          </li>
        ))}
      </ul>
    </>
  );
}

export function NextSeasonPage() {
  const [params, setParams] = useSearchParams();
  // Loaded before any screen shows
  const current = useQuery(meQuery).data?.current_season ?? "";
  const search = params.toString();
  const rested = useRested(search);
  const query = useQuery({ ...nextSeasonQuery(rested), placeholderData: (before) => before });
  const pending = search !== rested || query.isPlaceholderData;
  // The days stay to be changed when an answer fails
  const [kept, setKept] = useState<NextComparison>();
  if (query.data && query.data !== kept) setKept(query.data);
  const found = query.data ?? kept;
  const [touched, setTouched] = useState(false);
  const editor = useTicketEditor();

  const basis = params.get("basis") || found?.basis || "";
  const wanted = wantedOf(params);
  // Replaced, so that Back leaves the page
  const go = (next: { basis: string; days?: string[] }) => {
    setTouched(true);
    setParams(next, { replace: true, preventScrollReset: true });
  };
  const change = (next: Map<number, number>) => go({ basis, days: [...next].map(([id, days]) => `${id}:${days}`) });
  const seasons = found ? [...new Set([basis, ...found.seasons])].toSorted().toReversed() : [];
  const failed = query.isError && !pending;
  const said = touched && !pending && !failed && found && found.rows.length > 0 ? sentence(found) : "";

  return (
    <Page>
      <Heading title={t("plan.title")} className="text-2xl leading-tight font-bold">
        {t("plan.title")}
      </Heading>
      {found && <p className="pb-3 text-sm text-text-muted">{t("plan.intro", { season: label(found.season) })}</p>}
      {seasons.length > 1 && (
        <label className="flex flex-wrap items-center gap-x-3">
          <span className="text-sm font-semibold">{t("plan.basis")}</span>
          <select
            value={basis}
            // The numbers are of one season's areas
            onChange={(event) => go({ basis: event.target.value })}
            className="min-h-11 max-w-full rounded-lg border border-border-strong bg-bg-card px-3 text-base text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
          >
            {seasons.map((each) => (
              <option key={each} value={each}>
                {t(each === current ? "plan.thisSeason" : "plan.lastSeason")}
              </option>
            ))}
          </select>
        </label>
      )}
      {!found && !failed && <Loading />}
      {failed && (
        <>
          <Failed
            error={query.error}
            retry={() => void query.refetch()}
            texts={{ gone: t("compare.gone"), plan: t("compare.plan") }}
          />
          {wanted.size > 0 && !found && (
            <button type="button" className={link} onClick={() => go({ basis: params.get("basis") ?? "" })}>
              {t(basis && basis !== current ? "plan.asLast" : "plan.asThis")}
            </button>
          )}
        </>
      )}
      <div aria-busy={pending} data-pending={pending || undefined}>
        {found && (found.verdict === "no_offers" || !found.areas.length) && !failed && (
          <Note>
            <p>
              {found.verdict === "no_offers"
                ? t("compare.noOffers", { season: label(found.season) })
                : t("compare.noDays", { season: label(found.basis) })}
            </p>
            {found.left_out.length > 0 && (
              <p className="pt-2 text-sm">{t("compare.leftOut", { names: found.left_out.join(", ") })}</p>
            )}
          </Note>
        )}
        {found && found.verdict !== "no_offers" && found.areas.length > 0 && (
          <>
            {!failed && (
              <>
                <Top found={found} current={current} pending={pending} />
                <Saved found={found} editor={editor} />
                {/* A price entered here is this season's: next season's is not the user's to know */}
                {found.verdict === "incomplete" && <Missing found={found} season={current} editor={editor} />}
              </>
            )}
            <Days
              areas={found.areas}
              basis={found.basis}
              current={current}
              wanted={found.basis === basis ? wanted : new Map()}
              stale={found.basis !== basis}
              change={change}
            />
            {!failed && (
              <>
                <Options found={found} />
                <Counted
                  found={found}
                  days={count("plan.counted", found.days)}
                  earlier={new Set(found.tickets.filter((area) => area.from_last_season).map((area) => area.id))}
                />
              </>
            )}
          </>
        )}
      </div>
      <output data-said className="sr-only">
        {said}
      </output>
    </Page>
  );
}
