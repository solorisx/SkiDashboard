import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Fragment, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router";

import { type DayRow, daysQuery, seasonQuery } from "../api/days";
import { meQuery } from "../api/me";
import { Lead } from "../app/look";
import { action, columns, Failed, Heading, Loading, Page, secondary } from "../app/ui";
import { OnDemand } from "../app/onDemand";
import { formatDate, formatNumber } from "../format";
import { InstallCard } from "../install/prompt";
import { t, tn } from "../messages";
import { NewChip } from "../lines/NewChip";
import { newText } from "./newText";
import { SeasonCard } from "./SeasonCard";

/** `byDate`: in a list of one area the date leads, and the area isn't named. */
export function Row({ day, byDate = false }: { day: DayRow; byDate?: boolean }) {
  const isNew = newText(day.new);
  // A row has no start point: the API calls a day uncovered when it is analysed and has neither area nor lift ride
  const uncovered = day.processed && !day.area && !day.lift_rides;
  const descent = day.processed && Math.round(day.descent ?? 0) > 0 && t("day.descent", { metres: formatNumber(day.descent) });
  return (
    <li data-day={day.id} className="@container border-b border-border last:border-0">
      <Link
        to={`/days/${day.id}`}
        className="flex min-h-16 items-center justify-between gap-3 px-4 py-2 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link @max-[14rem]:flex-col @max-[14rem]:items-start @max-[14rem]:justify-center @max-[14rem]:gap-1 @max-[14rem]:px-2"
      >
        <span className="min-w-0">
          <span className="block truncate font-semibold @max-[14rem]:whitespace-normal">
            {byDate ? formatDate(day.date, "UTC") : (day.area?.name ?? t(uncovered ? "day.uncoveredShort" : "days.noArea"))}
          </span>
          <span className="block text-sm text-text-muted">
            {byDate ? descent : formatDate(day.date, "UTC")}
            {!byDate && descent && ` · ${descent}`}
          </span>
          {day.device && <span className="block truncate text-sm text-text-muted @max-[14rem]:whitespace-normal">{day.device}</span>}
        </span>
        <span className="shrink-0 text-right text-sm text-text-muted @max-[14rem]:text-left">
          {!day.processed ? (
            t("days.processing")
          ) : isNew ? (
            <NewLines day={day} />
          ) : day.lift_rides ? (
            tn("day.liftRides", day.lift_rides)
          ) : uncovered ? (
            ""
          ) : (
            t("days.noLiftRides")
          )}
        </span>
      </Link>
    </li>
  );
}

/** A chip for the new pistes and one for the new lifts. */
function NewLines({ day }: { day: DayRow }) {
  const lines = [newText({ pistes: day.new.pistes, lifts: 0 }), newText({ pistes: 0, lifts: day.new.lifts })];
  return lines.filter(Boolean).map((line) => (
    <span key={line} className="block py-px @max-[14rem]:mr-2 @max-[14rem]:inline-block">
      <NewChip>{line}</NewChip>
    </span>
  ));
}

export const useDayList = (options: typeof daysQuery, enabled = true) => useInfiniteQuery({ ...options, enabled });
type DayListQuery = ReturnType<typeof useDayList>;

/** A season's heading; with `linked`, it leads to the season's page. */
function SeasonHeading({ season, linked }: { season: string; linked: boolean }) {
  const title = t("days.season", { season: season.replace(/-\d\d/, "/") }); // "2024/25", as on the season's page
  if (!linked) return <h2 className="pt-3 pb-2 font-semibold text-text-secondary">{title}</h2>;
  return (
    <h2 className="pt-1 font-semibold text-text-secondary">
      <Link to={`/season?season=${season}`} className="flex min-h-11 items-center gap-1 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link">
        {title}
        <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 shrink-0 fill-none stroke-link stroke-2" strokeLinecap="round" strokeLinejoin="round">
          <path d="m9 6 6 6-6 6" />
        </svg>
      </Link>
    </h2>
  );
}

/**
 * The loaded days by season, with "Show older days" and the retry of a failed load. `area`: the list is that of a page
 * about one area; its days lead with the date. After "Show older days" the first of the new days has the focus.
 */
export function DayList({ query, linked = false, area }: { query: DayListQuery; linked?: boolean; area?: number }) {
  // An import while the list is open shifts rows between pages: keep each day once
  const rows = query.data?.pages.flatMap((page) => page.items) ?? [];
  const days = [...new Map(rows.map((day) => [day.id, day])).values()];
  const seasons = [...new Set(days.map((day) => day.season))];
  const more = useRef<HTMLButtonElement>(null);
  // The days shown when older ones were asked for
  const before = useRef<Set<number>>(undefined);
  useEffect(() => {
    const first = before.current && days.find((day) => !before.current!.has(day.id));
    if (!first) return;
    before.current = undefined;
    // Not where the focus has been taken elsewhere meanwhile
    if (document.activeElement === document.body || document.activeElement === more.current) {
      document.querySelector<HTMLElement>(`[data-day="${first.id}"] a`)?.focus();
    }
  });
  const older = () => {
    if (query.isFetchingNextPage) return;
    before.current = new Set(days.map((day) => day.id));
    void query.fetchNextPage();
  };
  return (
    <>
      {seasons.map((season) => (
        <Fragment key={season}>
          <SeasonHeading season={season} linked={linked} />
          <ul className="rounded-xl border border-border bg-bg-card">
            {days
              .filter((day) => day.season === season)
              .map((day) => (
                <Row key={day.id} day={day} byDate={area !== undefined && day.area?.id === area} />
              ))}
          </ul>
        </Fragment>
      ))}
      {query.isError && <Failed error={query.error} retry={() => void (query.isFetchNextPageError ? query.fetchNextPage() : query.refetch())} />}
      {query.hasNextPage && !query.isError && (
        <button
          ref={more}
          type="button"
          aria-disabled={query.isFetchingNextPage || undefined}
          className={`${action} mt-4 ${query.isFetchingNextPage ? "opacity-60" : ""}`}
          onClick={older}
        >
          {query.isFetchingNextPage ? t("app.loading") : t("days.more")}
        </button>
      )}
    </>
  );
}

/** Also the current app's key (core/templates/includes/read_again.html): closed in one, closed in both. */
const READ_AGAIN = "slopelog-read-again";

function closedBefore() {
  try {
    return localStorage.getItem(READ_AGAIN) === "closed";
  } catch {
    return false;
  }
}

/** Older days were read again, and figures and badges may differ. */
function ReadAgain() {
  const [closed, setClosed] = useState(closedBefore);
  if (closed) return null;
  const close = () => {
    try {
      localStorage.setItem(READ_AGAIN, "closed");
    } catch {
      // Without storage it shows again next time
    }
    document.querySelector<HTMLElement>("main h1")?.focus({ preventScroll: true });
    setClosed(true);
  };
  return (
    <div data-read-again className="mb-3 flex items-start gap-1 rounded-xl border border-border-strong bg-bg-card pl-4">
      <p className="min-w-0 flex-1 py-3 text-sm">{t("days.readAgain")}</p>
      <button
        type="button"
        aria-label={t("days.readAgain.close")}
        onClick={close}
        className="flex size-11 shrink-0 items-center justify-center rounded-lg text-text-muted focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link"
      >
        <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 fill-none stroke-current stroke-2" strokeLinecap="round">
          <path d="M6 6l12 12M18 6 6 18" />
        </svg>
      </button>
    </div>
  );
}

const welcome = (screen: typeof import("./Welcome")) => <screen.Welcome />;

const hasDays = (data: DayListQuery["data"]) => data?.pages.some((page) => page.items.length);

/** Said once after a day was deleted, which leads here. */
function Deleted({ className }: { className: string }) {
  const state = useLocation().state as { deleted?: boolean } | null;
  const navigate = useNavigate();
  const [deleted] = useState(!!state?.deleted);
  const [said, setSaid] = useState("");
  useEffect(() => {
    // Not again on Back or a reload
    if (state?.deleted) void navigate(".", { replace: true, state: null });
  }, [state, navigate]);
  useEffect(() => {
    // Set after the region is there, so that it is announced
    const timer = deleted ? setTimeout(() => setSaid(t("day.deleted"))) : undefined;
    return () => clearTimeout(timer);
  }, [deleted]);
  if (!deleted) return null;
  return <output className={said ? `block font-semibold ${className}` : "sr-only"}>{said}</output>;
}

export function DaysPage() {
  // "No days" is only believed once asked for here: an import may have changed it since the list was last shown
  const query = useInfiniteQuery({ ...daysQuery, refetchOnMount: ({ state }) => (hasDays(state.data) ? true : "always") });
  const none = !!query.data && !hasDays(query.data);
  // Asked here, so that it goes out with the list
  const season = useQuery(seasonQuery);
  // An answer kept from before the field has none
  const readAgain = useQuery(meQuery).data?.read_again === true;
  // Once shown, the welcome stays when a later request fails
  const [welcomed, setWelcomed] = useState(false);
  if (none && query.isFetchedAfterMount && !query.isError && !welcomed) setWelcomed(true);
  if (query.isPending || (none && !query.isFetchedAfterMount)) {
    return (
      <Page>
        {/* The band, as high as with its heading and button */}
        <Lead>
          <div className="min-h-11 sm:hidden" />
        </Lead>
        {/* Clear of the band */}
        <div className="max-sm:pt-5">
          <Loading />
        </div>
      </Page>
    );
  }
  if (query.isError && (!query.data || (none && !welcomed))) {
    return (
      <Page>
        <Failed page error={query.error} retry={() => void query.refetch()} />
      </Page>
    );
  }
  if (none) {
    return (
      <>
        <Deleted className="px-4 pt-3" />
        <OnDemand part="welcome" title={t("app.name")} show={welcome} />
      </>
    );
  }
  // Without a season card there is one thing on the page: the days
  const card = !season.data || season.data.now.days > 0 || !!season.data.before;
  return (
    <Page wide={card}>
      <Lead>
        <Deleted className="pb-2" />
        {/* The button goes below the title where there is no room beside it */}
        <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1 sm:gap-x-3 sm:pb-3">
          <Heading title={t("days.title")} className="text-2xl font-bold">
            {t("days.title")}
          </Heading>
          {/* Narrower on a phone, so that it stays beside the title with the wider fonts of some machines */}
          <Link to="/import" className={`${secondary} max-sm:px-3`}>
            {t("days.add")}
          </Link>
        </div>
      </Lead>
      {readAgain && <ReadAgain />}
      <div className={card ? columns.narrow : undefined}>
        <div>
          <SeasonCard query={season} />
          <InstallCard />
        </div>
        <div>
          <DayList query={query} linked />
        </div>
      </div>
    </Page>
  );
}
