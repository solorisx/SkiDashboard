import { useQuery } from "@tanstack/react-query";
import { Fragment } from "react";
import { Link, useSearchParams } from "react-router";

import { type TripRow, tripName, tripsQuery } from "../api/trips";
import { Failed, Heading, Loading, Page } from "../app/ui";
import { formatDateRange, formatNumber } from "../format";
import { translator } from "../messages";
import { en } from "../messages/en";

// Loaded with these screens and not with the app
export const { t, tn } = translator({
  ...en,
  "trips.title": "Your trips",
  "trips.intro": "Ski days with at most one day off in between.",
  "trips.only": "Trips {count}",
  "trips.all": "With single days {count}",
  "trips.days.one": "day",
  "trips.days.other": "days",
  "trips.empty": "No trip yet",
  "trips.emptyText": "Two ski days with at most one day off between them become a trip here, by themselves.",
  "trip.one": "Trip",
  "trip.back": "Go to your trips",
  "trip.notFound": "This trip doesn't exist.",
  "trip.skiDays": "Ski days",
  "trip.best": "Most, on {date}",
  "trip.metres": "{metres} m",
  "trip.days": "Days",
  "trip.rename": "Rename the trip",
  "trip.name": "Name of the trip",
  "trip.save": "Save",
  "trip.saving": "Saving…",
  "trip.cancel": "Cancel",
  "trip.automatic": "Use the automatic name",
  "trip.automaticName": "“{name}”",
  "trip.saved": "Name saved",
  "trip.empty": "Enter a name.",
  "trip.tooLong": "Use at most {count} characters.",
  "trip.refused": "This name can't be used. Change it and try again.",
  "trip.offline": "The name wasn't saved. Check your connection and try again.",
  "trip.failed": "The name couldn't be saved. Try again.",
} as const);

const separator = " · ";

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
            {/* A line breaks between the dates and the metres, not within them */}
            <span className="inline-block">{formatDateRange(trip.start, trip.end)}</span>
            {descent > 0 && (
              <>
                {separator}
                <span className="inline-block">{t("day.descent", { metres: formatNumber(descent) })}</span>
              </>
            )}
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
  if (query.isPending) return <Loading />;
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
  return (
    <Page>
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
          <ul className="rounded-xl border border-border bg-bg-card">
            {shown
              .filter((trip) => trip.season === season)
              .map((trip) => (
                <Row key={trip.id} trip={trip} />
              ))}
          </ul>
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
