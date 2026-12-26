import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef } from "react";
import { Link, useSearchParams } from "react-router";

import { allTotalsQuery } from "../api/areas";
import { type Badges, badgesQuery } from "../api/badges";
import { columns, Failed, Heading, link, Page } from "../app/ui";
import { areaName, badgeName, isPlaces, KNOWN, placeName } from "../days/Medals";
import { formatCountry, formatDate } from "../format";
import { Medal } from "../lines/Medal";
import { t, tn } from "../messages/badges";
import { Chevron } from "./Totals";

type Earned = Badges["earned"][number];
type Next = Badges["next"][number];
type Badge = Earned | Next;
type Place = NonNullable<Badge["area"]>;

const LICENCE = "https://opendatacommons.org/licenses/odbl/";

/** So many of those within reach show before "Show all". */
const FIRST = 4;

/** As the cards of countries name them. */
const countryName = (code: string | null) =>
  code && /^[A-Z]{2}$/.test(code)
    ? placeName({ code, name: "", name_en: formatCountry(code, "en"), name_de: formatCountry(code, "de"), name_fr: formatCountry(code, "fr") })
    : null;

/** A family the app has no words for yet is left out. */
const isKnown = ({ family }: Badge) => KNOWN.has(family);

const isNetwork = ({ family }: Badge) => family === "network_visited" || family === "network_half";

/** Put together here and not taken from `name`, which names the area too. */
const nameOf = (badge: Badge) => (isPlaces(badge) && !badge.place ? badge.name : badgeName(badge));

/** The country of a region, which its code begins with; a country needs none. */
const countryOf = ({ family, place }: Badge) => (family === "region" ? (countryName(place?.code.slice(0, 2) ?? null) ?? null) : null);

/** What a family counts. A first visit counts nothing. */
const unitOf = (family: Exclude<Badge["family"], "visit">) =>
  family === "lifts" || family === "pistes" || family === "blue" || family === "red" || family === "black" ? family : "areas";

/** The area's page, where one can be opened: an area the app doesn't cover has a name and no page. */
const areaPage = (area: Place | null) => (area?.has_page ? `/areas/${area.id}` : null);
const passList = (name: string) => `/areas?${new URLSearchParams({ pass: name })}`;

/** Where what is missing for the badge is shown: nowhere for a country or region, which has no area and no page. */
function missing(badge: Badge) {
  if (badge.family === "visit") return null;
  if (isNetwork(badge)) return badge.network && passList(badge.network.name);
  const page = areaPage(badge.area);
  return page && `${page}?show=left&kind=${badge.family}`;
}

const card = "rounded-xl border border-border bg-bg-card";
const focus = "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link";
const sectionTitle = "pt-6 pb-3 text-xl font-bold";

/** Says that it opens something. With large text on a small phone the words have the room. */
const Opens = () => (
  <span className="flex @max-[14rem]:hidden">
    <Chevron />
  </span>
);

/** A link where there is somewhere to go. */
function Target({ to, className, children }: { to: string | null; className: string; children: ReactNode }) {
  return to ? (
    <Link to={to} className={`${className} ${focus}`}>
      {children}
    </Link>
  ) : (
    <div className={className}>{children}</div>
  );
}

function NearRow({ badge }: { badge: Next }) {
  // `next` has no first visits
  const unit = unitOf(badge.family as Exclude<Next["family"], "visit">);
  const name = nameOf(badge);
  const where = isPlaces(badge)
    ? countryOf(badge)
    : isNetwork(badge)
      ? (badge.network?.name ?? "")
      : areaName(badge.area?.name ?? "");
  const to = missing(badge);
  const said = tn(`badges.said.${unit}`, badge.needed, { left: badge.to_go });
  return (
    <Target to={to} className="flex items-center gap-x-4 rounded-[inherit] px-4 py-3 @max-[16rem]:gap-x-2 @max-[16rem]:px-2">
      <span className="flex @max-[14rem]:hidden">
        <Medal family={badge.family} rarity={badge.rarity} share={badge.done / badge.needed} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block leading-tight font-semibold hyphens-auto">{name}</span>
        {where && <span className="block text-sm">{where}</span>}
        {/* One item: the level, and the two figures in one sentence */}
        <span className="sr-only">{t("badges.heard", { level: t(`rarity.${badge.rarity}`), left: said })}</span>
        <span aria-hidden="true" className="flex flex-wrap justify-between gap-x-3 text-sm tabular-nums">
          <span className="font-semibold">{tn(`badges.togo.${unit}`, badge.to_go)}</span>
          <span className="text-text-muted">{t("badges.of", { done: badge.done, needed: badge.needed })}</span>
        </span>
      </span>
      {/* Keeps the figures of a row without a page in line with the others */}
      {to ? <Opens /> : <span className="size-4 shrink-0 @max-[14rem]:hidden" />}
    </Target>
  );
}

/** The closest ones; "Show all" opens the rest in place and hands the focus to the first of them. */
function Near({ badges, all, showAll }: { badges: Next[]; all: boolean; showAll: () => void }) {
  const list = useRef<HTMLUListElement>(null);
  const opened = useRef(false);
  useEffect(() => {
    if (!all || !opened.current) return;
    opened.current = false;
    // A row that leads nowhere takes the focus itself
    const row = list.current?.children[FIRST] as HTMLElement | undefined;
    (row?.querySelector("a") ?? row)?.focus({ preventScroll: true });
  }, [all]);
  const shown = all ? badges : badges.slice(0, FIRST);
  return (
    <section aria-labelledby="near">
      <h2 id="near" className={sectionTitle}>
        {t("badges.near")}
      </h2>
      <ul ref={list} className={`@container divide-y divide-border ${card}`}>
        {shown.map((badge) => (
          <li
            key={`${badge.family}-${badge.area?.id}-${badge.network?.id}-${badge.place?.code}`}
            tabIndex={missing(badge) ? undefined : -1}
            className={`first:rounded-t-xl last:rounded-b-xl ${focus}`}
          >
            <NearRow badge={badge} />
          </li>
        ))}
      </ul>
      {shown.length < badges.length && (
        <button
          type="button"
          className={`${link} mt-1`}
          onClick={() => {
            opened.current = true;
            showAll();
          }}
        >
          {t("badges.showAll", { count: badges.length })}
        </button>
      )}
    </section>
  );
}

function EarnedRow({ badge }: { badge: Earned }) {
  const to = badge.new_since && badge.family !== "visit" ? missing(badge) : null;
  // Of an area and network that are both gone only the stored name says where
  const name = (isPlaces(badge) ? badge.place : isNetwork(badge) ? badge.network : badge.area) ? nameOf(badge) : badge.name;
  return (
    <Target to={to} className="flex items-center gap-x-4 rounded-[inherit] px-4 py-3 @max-[14rem]:flex-col @max-[14rem]:gap-y-2 @max-[14rem]:text-center">
      <Medal family={badge.family} rarity={badge.rarity} />
      <span className="flex min-w-0 flex-1 flex-col @max-[14rem]:items-center">
        <span className="leading-tight font-semibold hyphens-auto">{name}</span>
        <span className="pt-0.5 text-sm text-text-muted">
          {t("badges.when", { level: t(`rarity.${badge.rarity}`), date: formatDate(badge.date, "UTC") })}
        </span>
        {badge.new_since > 0 && badge.family !== "visit" && !isNetwork(badge) && (
          <span className="mt-1.5 self-start rounded-md border border-border-strong px-2 py-0.5 text-sm font-semibold @max-[14rem]:self-center">
            {tn(`badges.since.${unitOf(badge.family)}`, badge.new_since)}
          </span>
        )}
      </span>
      {to && <Opens />}
    </Target>
  );
}

type Card = { key: string; title: string; country: string | null; to: string | null; badges: Earned[] };

/** The card a badge belongs on, or null where what it is for is gone. */
function cardOf(badge: Earned, passes: Set<string>): Omit<Card, "badges"> | null {
  if (isPlaces(badge)) {
    const { place } = badge;
    return place ? { key: `place-${place.code}`, title: placeName(place), country: countryOf(badge), to: null } : null;
  }
  if (isNetwork(badge)) {
    const { network } = badge;
    if (!network) return null;
    const to = passes.has(network.name) ? passList(network.name) : null;
    return { key: `network-${network.id}`, title: network.name, country: null, to };
  }
  const { area } = badge;
  if (!area) return null;
  const country = countryName(area.country) ?? null;
  return { key: `area-${area.id}`, title: areaName(area.name), country, to: areaPage(area) };
}

/**
 * A card per area in the order of `earned`, which is newest first; then the networks, then countries and regions; last
 * what has none of them. `passes`: those the areas can be narrowed to. A network's card leads nowhere without one.
 */
function cardsOf(earned: Earned[], passes: Set<string>): Card[] {
  const cards = new Map<string, Card>();
  const unlisted: Card = { key: "unlisted", title: t("badges.unlisted"), country: null, to: null, badges: [] };
  for (const badge of earned) {
    const own = cardOf(badge, passes);
    if (!own) {
      unlisted.badges.push(badge);
      continue;
    }
    let found = cards.get(own.key);
    if (!found) cards.set(own.key, (found = { ...own, badges: [] }));
    found.badges.push(badge);
  }
  const rank = ({ key }: Card) => (key.startsWith("area-") ? 0 : key.startsWith("network-") ? 1 : 2);
  return [...[...cards.values()].toSorted((a, b) => rank(a) - rank(b)), ...(unlisted.badges.length ? [unlisted] : [])];
}

function AreaCard({ title, country, to, badges }: Card) {
  return (
    <section className={`@container ${card}`}>
      <h3>
        <Target to={to} className="flex items-center justify-between gap-3 rounded-t-xl px-4 py-3">
          <span className="min-w-0">
            <span className="block text-lg leading-tight font-bold hyphens-auto">{title}</span>
            {country && <span className="block text-xs font-normal text-text-muted">{country}</span>}
          </span>
          {to && <Opens />}
        </Target>
      </h3>
      <ul>
        {badges.map((badge) => (
          <li key={`${badge.family}-${badge.day_id}-${badge.name}`} className="border-t border-border last:rounded-b-xl">
            <EarnedRow badge={badge} />
          </li>
        ))}
      </ul>
    </section>
  );
}

const bar = (width: string) => (
  <span className="flex h-5 items-center">
    <span className={`h-3.5 rounded-md bg-border ${width}`} />
  </span>
);

/** In the room of the list while the answer takes its seconds: a heading and four rows of the size of real ones. */
function Waiting() {
  return (
    <>
      <output className="sr-only">{t("app.loading")}</output>
      <div aria-hidden="true" data-waiting>
        <div className={sectionTitle}>
          <span className="flex h-7 items-center">
            <span className="h-5 w-32 rounded-md bg-border" />
          </span>
        </div>
        <ul className={`divide-y divide-border ${card}`}>
          {Array.from({ length: FIRST }, (_, i) => (
            <li key={i} className="flex items-center gap-4 px-4 py-3">
              <span className="size-11 shrink-0 rounded-full border-4 border-border" />
              <span className="min-w-0 flex-1">
                {bar("w-2/5")}
                {bar("w-1/3")}
                {bar("w-3/5")}
              </span>
            </li>
          ))}
        </ul>
      </div>
    </>
  );
}

/** What the page lists: the earned ones and those on the way. */
function listed(badges: Badges) {
  const earned = badges.earned.filter(isKnown);
  const known = badges.next.filter(isKnown);
  // One not begun is not in progress; where that would leave the page blank, it stays
  const begun = known.filter((badge) => badge.done > 0);
  // Then no more than show at once: "Show all" speaks of those in progress
  const next = begun.length || earned.length ? begun : known.slice(0, FIRST);
  return { earned, next };
}

function Lists({ badges }: { badges: Badges }) {
  const { earned, next } = listed(badges);
  // In the address, so that Back from an area returns to the same list
  const [params, setParams] = useSearchParams();
  const all = params.has("all");
  const totals = useQuery({ ...allTotalsQuery, enabled: earned.some((badge) => isNetwork(badge) && badge.network) });
  // As Areas picks them: a pass without a covered area can't be chosen there
  const passes = new Set(totals.data?.passes.filter((pass) => pass.area_ids.length > 0).map((pass) => pass.name));
  // Both empty: no ski day yet. Judged by the answer, not by what of it is shown
  if (!badges.earned.length && !badges.next.length) {
    return (
      <div className="pt-4">
        <p>{t("areas.empty")}</p>
        <Link className={link} to="/import">
          {t("days.import")}
        </Link>
      </div>
    );
  }
  return (
    <>
      <div className={next.length && earned.length ? columns.equal : undefined}>
        {next.length > 0 && (
          <Near badges={next} all={all} showAll={() => setParams({ all: "1" }, { replace: true, preventScrollReset: true })} />
        )}
        {earned.length > 0 && (
          <section aria-labelledby="earned">
            <h2 id="earned" className={sectionTitle}>
              {t("badges.earned")} <span className="font-normal text-text-muted tabular-nums">{earned.length}</span>
            </h2>
            <div className="space-y-4">
              {cardsOf(earned, passes).map(({ key, ...found }) => (
                <AreaCard key={key} {...found} />
              ))}
            </div>
          </section>
        )}
      </div>
      {(earned.some(isPlaces) || (all ? next : next.slice(0, FIRST)).some(isPlaces)) && (
        <p className="pt-6 text-xs text-text-muted">
          {t("badges.credit")}
          <br />
          <a className={link} href={LICENCE}>
            {t("badges.licence")}
          </a>
        </p>
      )}
    </>
  );
}

export function BadgesPage() {
  const { data, error, isError, refetch } = useQuery(badgesQuery);
  const lists = data && listed(data);
  // Two lists, or one while they load and after a failure, so that the heading stays where it is
  const wide = lists ? lists.next.length > 0 && lists.earned.length > 0 : data !== null;
  return (
    <Page wide={wide}>
      <Heading title={t("badges.title")} className="text-2xl font-bold">
        {t("badges.title")}
      </Heading>
      <p className="pt-1 text-sm text-text-muted">{t("badges.intro")}</p>
      {data ? (
        <Lists badges={data} />
      ) : data === null ? (
        <p className="pt-4">{t("badges.planLimit")}</p>
      ) : isError ? (
        <Failed error={error} texts={{}} retry={() => void refetch()} />
      ) : (
        <div className={columns.equal}>
          <div>
            <Waiting />
          </div>
        </div>
      )}
    </Page>
  );
}
