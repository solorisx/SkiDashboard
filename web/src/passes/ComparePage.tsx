import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef } from "react";
import { useSearchParams } from "react-router";

import { meQuery } from "../api/me";
import { type Comparison, type ComparisonRow, comparisonQuery, type TicketDay } from "../api/passes";
import { Failed, Heading, link, Loading, Page } from "../app/ui";
import { formatNumber } from "../format";
import { t, tn } from "../messages/passes";
import { card, fullDate, money, Note, priceText } from "./PassesPage";
import { buttonId, type Editor, PriceForm, useTicketEditor } from "./PriceForm";

type ComparedPass = ComparisonRow["passes"][number];

export const label = (season: string) => `${season.slice(0, 4)}/${season.slice(7)}`;

const range = ({ low, high }: ComparisonRow) => priceText(low, low.amount === high.amount ? null : high);

/** The total of a row; a lower bound while ticket days lack a price. */
export const total = (row: ComparisonRow) =>
  row.unpriced_days ? t("passes.atLeast", { amount: money(row.low) }) : range(row);

/** "Fictive Card + Home Hill", or day tickets only. */
export const title = ({ passes }: ComparisonRow) => passes.map((pass) => pass.name).join(" + ") || t("compare.ticketsOnlyTitle");

/** A row, or the user's own passes, as it stands within a sentence. */
export function inSentence(found: Comparison, at: number | null) {
  if (at === null) return tn("compare.yourPass", found.mine!.passes.length);
  const row = found.rows[at]!;
  return row.passes.length ? title(row) : t("compare.ticketsOnly");
}

/** Whole keys, so that a missing one doesn't compile: [the total, a lower bound]. */
const CHEAPEST = {
  compare: {
    passes: ["compare.cheapest", "compare.cheapest.atLeast"],
    tickets: ["compare.cheapestTickets", "compare.cheapestTickets.atLeast"],
  },
  plan: {
    passes: ["plan.cheapest", "plan.cheapest.atLeast"],
    tickets: ["plan.cheapestTickets", "plan.cheapestTickets.atLeast"],
  },
} as const;

/** The row that was, or would be, cheapest: a whole sentence for passes by name and for day tickets only. */
export function cheapest(ahead: keyof typeof CHEAPEST, row: ComparisonRow) {
  const bound = row.unpriced_days > 0 ? 1 : 0;
  const amount = bound ? money(row.low) : range(row);
  if (!row.passes.length) return t(CHEAPEST[ahead].tickets[bound], { amount });
  return tn(CHEAPEST[ahead].passes[bound], row.passes.length, { what: title(row), amount });
}

function headline(found: Comparison) {
  const [first, second] = found.named;
  if (found.verdict === "incomplete") {
    return tn("compare.noPrice", found.missing.length, { count: formatNumber(found.missing.length) });
  }
  if (found.verdict === "close") {
    return t("compare.close", { first: inSentence(found, first!), second: inSentence(found, second!) });
  }
  if (first === null) return t(found.running ? "compare.yoursSoFar" : "compare.yours");
  return cheapest("compare", found.rows[first!]!);
}

export const large = "text-[length:max(1rem,min(1.5rem,8vw))] leading-tight font-extrabold tracking-tight text-balance";

function Top({ found }: { found: Comparison }) {
  return (
    <section data-card data-top className={card}>
      <p className="text-sm text-text-muted">
        {found.running
          ? tn("compare.soFar", found.days, { count: formatNumber(found.days) })
          : tn("passes.days", found.days, { count: formatNumber(found.days) })}
      </p>
      <h2 className={large}>{headline(found)}</h2>
      {found.verdict === "incomplete" && <p className="pt-1 text-sm text-text-secondary">{tn("compare.noWinner", found.missing.length)}</p>}
      {found.left_out.length > 0 && (
        <p className="pt-1 text-sm font-semibold">{t("compare.leftOut", { names: found.left_out.join(", ") })}</p>
      )}
    </section>
  );
}

/** The areas without a price, each with its form. */
export function Missing({ found, season, editor }: { found: Comparison; season: string; editor: Editor }) {
  return (
    <ul className="mt-3 rounded-xl border border-border bg-bg-card">
      {found.missing.map((area) => {
        // The form speaks of days of one ski area; its key is the area, as two areas can share a date
        const key = `area-${area.id}`;
        const days: TicketDay[] = area.days.map(() => ({
          date: key,
          season,
          areas: [{ id: area.id, name: area.name, price: null, price_high: null, own: false }],
          day_ids: [],
          ticket: null,
          other_ticket: null,
          ticket_high: null,
          other_ticket_high: null,
          source: null,
        }));
        return (
          <li key={area.id} data-missing className="border-b border-border last:border-0">
            <div className="flex flex-wrap items-center justify-between gap-x-3 px-[min(1rem,4vw)] py-1">
              <p className="min-w-0 flex-1 basis-40">
                <span className="block font-bold">{area.name}</span>
                <span className="block text-sm text-text-muted">
                  {tn("passes.days", area.days.length, { count: formatNumber(area.days.length) })}
                </span>
              </p>
              <button
                type="button"
                aria-label={t("compare.enterFor", { area: area.name })}
                id={buttonId(key)}
                aria-expanded={editor.open === key}
                className={link}
                onClick={() => editor.show(key)}
              >
                {t("compare.enter")}
              </button>
            </div>
            {area.currency && (
              <p className="px-[min(1rem,4vw)] pb-2 text-sm">{t("compare.noRate", { currency: area.currency })}</p>
            )}
            {editor.open === key && (
              <PriceForm day={days[0]!} prices={{ editor, days, passCurrency: found.currency, summary: () => "" }} />
            )}
          </li>
        );
      })}
    </ul>
  );
}

/** What was saved. The row of the area is gone by then, so it stands here and takes the focus. */
export function Saved({ found, editor }: { found: Comparison; editor: Editor }) {
  const { saved } = editor;
  const ref = useRef<HTMLOutputElement>(null);
  // Gone once the new figures are drawn, which can be a moment after the save
  const gone = saved !== null && !found.missing.some((area) => area.id === saved.areaId);
  useEffect(() => {
    if (gone) ref.current?.focus();
  }, [gone]);
  let text = "";
  if (saved) {
    const skied = [...found.tickets, ...found.missing]
      .filter((area) => area.id === saved.areaId)
      .reduce((sum, area) => sum + (typeof area.days === "number" ? area.days : area.days.length), 0);
    text = saved.fresh ? tn("price.savedFor", skied, { count: formatNumber(skied) }) : t("price.savedStale");
  }
  return (
    <div className={saved ? "flex flex-wrap items-center gap-x-3 pt-3 text-sm font-semibold" : ""}>
      <output ref={ref} tabIndex={-1} data-saved className="block min-w-0">
        {text}
      </output>
      {saved && !saved.fresh && (
        <button type="button" className={link} onClick={() => void editor.retry()}>
          {t("app.retry")}
        </button>
      )}
    </div>
  );
}

const count = (key: "compare.onPass" | "compare.onPasses" | "compare.dayTickets" | "compare.unpriced", n: number) =>
  tn(key, n, { count: formatNumber(n) });

/** `ahead`: a row of next season, where the pre-sale is still on. */
type RowProps = { row: ComparisonRow; badge?: string | undefined; note?: string | undefined; mine?: boolean; ahead?: boolean };

export function Row({ row, badge, note, mine = false, ahead = false }: RowProps) {
  const [presale, presaleOne] = ahead ? (["plan.presale", "plan.presaleOne"] as const) : (["compare.presale", "compare.presaleOne"] as const);
  const tickets = row.ticket_days - row.unpriced_days;
  const parts = [
    row.passes.length ? count(row.passes.length > 1 ? "compare.onPasses" : "compare.onPass", row.days_on_passes) : "",
    tickets || !row.passes.length ? count("compare.dayTickets", tickets) : "",
    row.unpriced_days ? count("compare.unpriced", row.unpriced_days) : "",
  ];
  return (
    <div data-row className="px-[min(1rem,4vw)] py-3">
      {badge && (
        <p className="pb-1">
          <span className="rounded-full border border-border-strong px-3 text-xs font-semibold">{badge}</span>
        </p>
      )}
      <p className="flex flex-wrap items-baseline justify-between gap-x-3">
        <span className="min-w-0 leading-tight font-bold">{title(row)}</span>
        <span className="ml-auto font-bold tabular-nums">{total(row)}</span>
      </p>
      <p className="text-sm text-text-secondary">{parts.filter(Boolean).join(", ")}</p>
      {row.passes
        .filter((pass) => pass.presale_until)
        .map((pass) => (
          <p key={pass.name} className="text-sm text-text-muted">
            {t(row.passes.length > 1 ? presale : presaleOne, {
              name: pass.name,
              amount: money(pass.price),
              date: fullDate(pass.presale_until!),
              later: money(pass.later_price!),
            })}
          </p>
        ))}
      {mine && row.passes.some((pass) => pass.limited) && (
        <p className="pt-1 text-sm text-text-muted">{t(ahead ? "plan.limited" : "compare.limited")}</p>
      )}
      {note && <p className="pt-1 text-sm font-semibold">{note}</p>}
    </div>
  );
}

export const box = "rounded-xl border border-border bg-bg-card";
export const heading = "pt-5 pb-1.5 font-semibold text-text-secondary";

function Rows({ found }: { found: Comparison }) {
  const badge = (at: number | null) => {
    if (!found.named.includes(at)) return undefined;
    return t(found.verdict === "close" ? "compare.badgeClose" : "compare.badge");
  };
  // Without an own pass, day tickets only are what the user did
  const did = found.mine ?? (found.mine_left_out ? null : found.rows.find((row) => !row.passes.length)!);
  return (
    <>
      <h2 className={heading}>{t("compare.did")}</h2>
      <div data-mine className={box}>
        {did ? (
          <Row
            row={did}
            mine={did === found.mine}
            badge={badge(found.mine ? null : found.rows.indexOf(did))}
            note={did === found.mine && did.unpriced_days && found.verdict !== "incomplete" ? t("compare.mineUnpriced") : undefined}
          />
        ) : (
          <p className="px-[min(1rem,4vw)] py-3">{t("compare.mineLeftOut")}</p>
        )}
      </div>
      <h2 className={heading}>{t(found.verdict === "incomplete" ? "compare.unordered" : "compare.options")}</h2>
      <ul data-rows className={box}>
        {found.rows.map((row, at) => (
          <li key={`${at} ${title(row)}`} className="border-b border-border last:border-0">
            <Row row={row} badge={badge(at)} />
          </li>
        ))}
      </ul>
    </>
  );
}

function Part({ title: name, children }: { title: string; children: ReactNode }) {
  return (
    <>
      <h3 className="pt-3 font-semibold">{name}</h3>
      <ul className="text-sm text-text-secondary">{children}</ul>
    </>
  );
}

/** Each pass of the rows once; the user's own at the price paid. */
function passesOf(found: Comparison) {
  const listed = new Map<string, ComparedPass & { own: boolean }>();
  const add = (pass: ComparedPass, own: boolean) =>
    listed.set(`${own} ${pass.name} ${pass.valid_from}`, { ...pass, own });
  for (const pass of found.mine?.passes ?? []) add(pass, true);
  for (const row of found.rows) for (const pass of row.passes) add(pass, false);
  return [...listed];
}

/** "Home Hill: CHF 80, your price", the name set apart. */
function Listed({ name, parts }: { name: string; parts: string[] }) {
  // Split at the name, which is not filled in, to keep it where the language puts it
  const [before, behind] = t("compare.listed", { terms: parts.filter(Boolean).join(", ") }).split("{name}");
  return (
    <>
      {before}
      <span className="font-semibold text-text-primary">{name}</span>
      {behind}
    </>
  );
}

type CountedProps = {
  found: Comparison;
  /** The days, in a sentence. */
  days: string;
  /** Areas whose day ticket is not the season's own. */
  earlier?: Set<number>;
};

export function Counted({ found, days, earlier }: CountedProps) {
  const line = "py-1";
  return (
    <details className={`${box} mt-5 px-[min(1rem,4vw)]`}>
      <summary className="min-h-11 cursor-pointer py-2.5 font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link">
        {t("compare.counted")}
      </summary>
      <div data-counted className="pb-3">
        <p className="text-sm">{days}</p>
        {found.days_without_area > 0 && (
          <p className="pt-1 text-sm">
            {tn("without.noArea", found.days_without_area, { count: formatNumber(found.days_without_area) })}
          </p>
        )}
        <Part title={t("compare.passes")}>
          {passesOf(found).map(([key, pass]) => (
            <li key={key} className={line}>
              <Listed
                name={pass.name}
                parts={[
                  money(pass.price),
                  pass.own ? t("pass.yourPrice") : "",
                  pass.presale_until
                    ? t("compare.presaleTerms", { date: fullDate(pass.presale_until), later: money(pass.later_price!) })
                    : "",
                  t("compare.valid", { from: fullDate(pass.valid_from), until: fullDate(pass.valid_until) }),
                ]}
              />
            </li>
          ))}
        </Part>
        <Part title={t("compare.tickets")}>
          {found.tickets.map((area) => (
            <li key={`${area.id} ${area.currency}`} className={line}>
              <Listed
                name={area.name}
                parts={[
                  priceText(area.low, area.low.amount === area.high.amount ? null : area.high),
                  area.own ? t("pass.yourPrice") : "",
                  earlier?.has(area.id) ? t("plan.thisSeasons") : "",
                  tn("passes.days", area.days, { count: formatNumber(area.days) }),
                ]}
              />
            </li>
          ))}
          {found.missing.length > 0 && (
            <li className={line}>{t("compare.without", { names: found.missing.map((area) => area.name).join(", ") })}</li>
          )}
        </Part>
        {found.rates.length > 0 && (
          <Part title={t("compare.rates")}>
            {found.rates.map((rate) => (
              <li key={rate.currency} className={line}>
                {t("compare.rate", { currency: rate.currency, chf: rate.chf, date: fullDate(rate.valid_from) })}
              </li>
            ))}
          </Part>
        )}
        <p className="pt-3 text-sm">{t("compare.left")}</p>
      </div>
    </details>
  );
}

function Found({ found, season }: { found: Comparison; season: string }) {
  const editor = useTicketEditor();
  if (found.verdict === "no_offers" || found.verdict === "no_days") {
    return (
      <Note>
        <p>{t(found.verdict === "no_days" ? "compare.noDays" : "compare.noOffers", { season: label(season) })}</p>
        {found.left_out.length > 0 && (
          <p className="pt-2 text-sm">{t("compare.leftOut", { names: found.left_out.join(", ") })}</p>
        )}
      </Note>
    );
  }
  return (
    <>
      <Top found={found} />
      <Saved found={found} editor={editor} />
      {found.verdict === "incomplete" && <Missing found={found} season={season} editor={editor} />}
      <Rows found={found} />
      <Counted found={found} days={tn("compare.days", found.days, { count: formatNumber(found.days) })} />
    </>
  );
}

export function ComparePage() {
  const [params, setParams] = useSearchParams();
  // Loaded before any screen shows
  const current = useQuery(meQuery).data?.current_season;
  const season = params.get("season") ?? current ?? "";
  // The answer before stays for its seasons while another one is asked for
  const query = useQuery({ ...comparisonQuery(season), enabled: season !== "", placeholderData: (before) => before });
  const seasons = [...new Set([season, ...(query.data?.seasons ?? [])])].toSorted().toReversed();
  return (
    <Page>
      <Heading title={t("compare.title")} className="text-2xl leading-tight font-bold">
        {t("compare.title")}
      </Heading>
      <p className="pb-3 text-sm text-text-muted">{t("compare.intro")}</p>
      <label className="flex flex-wrap items-center gap-x-3">
        <span className="text-sm font-semibold">{t("compare.season")}</span>
        <select
          value={season}
          // Replaced, so that Back leaves the page
          onChange={(event) => setParams({ season: event.target.value }, { replace: true, preventScrollReset: true })}
          className="min-h-11 rounded-lg border border-border-strong bg-bg-card px-3 text-base text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
        >
          {seasons.map((each) => (
            <option key={each} value={each}>
              {label(each)}
            </option>
          ))}
        </select>
      </label>
      {query.data && !query.isPlaceholderData ? (
        <Found key={season} found={query.data} season={season} />
      ) : query.isError ? (
        <Failed
          error={query.error}
          retry={() => void query.refetch()}
          texts={{ gone: t("compare.gone"), plan: t("compare.plan") }}
        />
      ) : (
        <Loading />
      )}
    </Page>
  );
}
