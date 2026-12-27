import { useQuery } from "@tanstack/react-query";
import { Fragment } from "react";
import { Link, useSearchParams } from "react-router";

import { type TripRow, tripName, tripsQuery } from "../api/trips";
import { Failed, Heading, Loading, Page, Rows } from "../app/ui";
import { formatDateRange, formatNumber } from "../format";
import { t, tn } from "../messages/trips";

/** Parts side by side with a dot between them, which neither starts nor ends a line: that of a line's first part lies outside and is cut off. */
export function Dotted({ parts }: { parts: string[] }) {
  return (
    <span className="block overflow-hidden">
      <span className="-ml-4 flex flex-wrap">
        {parts.map((part) => (
          <span key={part} className="relative pl-4 before:absolute before:left-0 before:w-4 before:text-center before:content-['·']">
            {part}
          </span>
        ))}
      </span>
    </span>
  );
}

/** A single day is listed with the trips only once it has a name of its own. */
const isTrip = (trip: TripRow) => trip.days > 1 || trip.name !== null;

function Row({ trip }: { trip: TripRow }) {
  const descent = Math.round(trip.descent ?? 0);
  return (
    <li className="@container border-b border-border last:border-0">
      <Link
        to={`/trips/${trip.id}`}
        className="flex min-h-16 items-center gap-3 px-4 py-2 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link @max-[14rem]:flex-col @max-[14rem]:items-start @max-[14rem]:gap-1 @max-[14rem]:px-2"
      >
        <span className="min-w-0 flex-1">
          <span className="block font-semibold">{tripName(trip)}</span>
          {trip.name !== null && trip.areas.length > 0 && (
            <span className="block text-sm text-text-secondary">{trip.areas.map((area) => area.name).join(t("list.separator"))}</span>
          )}
          <span className="block text-sm text-text-muted">
            <Dotted parts={[formatDateRange(trip.start, trip.end), ...(descent > 0 ? [t("day.descent", { metres: formatNumber(descent) })] : [])]} />
          </span>
        </span>
        <span className="shrink-0 text-sm text-text-muted">
          <strong className="text-lg font-bold text-text-primary tabular-nums">{formatNumber(trip.days)}</strong> {tn("trips.days", trip.days)}
        </span>
        <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 shrink-0 fill-none stroke-current stroke-2 text-text-muted @max-[14rem]:hidden" strokeLinecap="round" strokeLinejoin="round">
          <path d="m9 6 6 6-6 6" />
        </svg>
      </Link>
    </li>
  );
}

export function TripsPage() {
  const query = useQuery(tripsQuery);
  const [params, setParams] = useSearchParams();
  const all = params.get("days") === "all";
  if (query.isPending) {
    return (
      <Page>
        <Loading />
      </Page>
    );
  }
  if (!query.data) {
    return (
      <Page>
        <Heading title={t("trips.title")} className="text-2xl font-bold">
          {t("trips.title")}
        </Heading>
        <Failed error={query.error} retry={() => void query.refetch()} texts={{}} />
      </Page>
    );
  }
  const only = query.data.filter(isTrip);
  const shown = all ? query.data : only;
  const seasons = [...new Set(shown.map((trip) => trip.season))];
  const choices = [
    { value: false, label: t("trips.only", { count: formatNumber(only.length) }) },
    { value: true, label: t("trips.all", { count: formatNumber(query.data.length) }) },
  ];
  // Without a row there is one thing on the page: what says so
  return (
    <Page wide={shown.length > 0}>
      <Heading title={t("trips.title")} className="pb-1 text-2xl font-bold">
        {t("trips.title")}
      </Heading>
      <p className="pb-3 text-sm text-text-muted">{t("trips.intro")}</p>
      {query.data.length > 0 && (
        // As the season switch of the areas; with large text the two buttons wrap
        <div className="inline-flex max-w-full flex-wrap rounded-lg bg-bg-card ring-1 ring-border-strong">
          {choices.map((choice) => (
            <button
              key={String(choice.value)}
              type="button"
              aria-pressed={choice.value === all}
              onClick={() => setParams(choice.value ? { days: "all" } : {}, { replace: true, preventScrollReset: true })}
              className="min-h-11 flex-auto rounded-lg px-3 text-sm font-semibold text-text-secondary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link aria-pressed:bg-btn-primary-bg aria-pressed:text-on-primary"
            >
              {choice.label}
            </button>
          ))}
        </div>
      )}
      {seasons.map((season) => (
        <Fragment key={season}>
          <h2 className="pt-5 pb-2 font-semibold text-text-secondary">{t("days.season", { season: season.replace("-", "/") })}</h2>
          <Rows>
            {shown
              .filter((trip) => trip.season === season)
              .map((trip) => (
                <Row key={trip.id} trip={trip} />
              ))}
          </Rows>
        </Fragment>
      ))}
      {!shown.length && (
        <div className="mt-4 rounded-xl border border-border bg-bg-card p-4">
          <h2 className="pb-1 font-semibold">{t("trips.empty")}</h2>
          <p className="text-sm text-text-muted">{t("trips.emptyText")}</p>
        </div>
      )}
      {query.isError && <Failed error={query.error} retry={() => void query.refetch()} texts={{}} />}
    </Page>
  );
}
