import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { useParams } from "react-router";

import { ApiError } from "../api/client";
import { dayQuery } from "../api/days";
import { renameTrip, type Trip, tripName, tripQuery, tripsQuery } from "../api/trips";
import { NotFoundPage } from "../app/NotFoundPage";
import { action, columns, Failed, Heading, link, Loading, message, Page, secondary } from "../app/ui";
import { Row } from "../days/DaysPage";
import { newText } from "../days/newText";
import { formatDateRange, formatDayMonth, formatNumber } from "../format";
import { t } from "../messages/trips";
import { Dotted } from "./TripsPage";

const MOST_CHARACTERS = 200;
/** Something that shows, as the server asks (api/trips.py): not only format characters, spaces, marks and blanks. */
const VISIBLE = /[^\p{Cc}\p{Cf}\p{Mn}\p{Me}\p{Z}\u115f\u1160\u3164\uffa0\u2800]/u;

/** The date with the most metres down, or nothing. Two recordings on a date count together. */
function best({ rides }: Trip) {
  const byDate = new Map<string, number>();
  for (const { date, descent, processed } of rides) if (processed) byDate.set(date, (byDate.get(date) ?? 0) + (descent ?? 0));
  return [...byDate].filter(([, descent]) => Math.round(descent) > 0).toSorted((a, b) => b[1] - a[1])[0];
}

/** As a day's figures (days/Stats.tsx): the metres large, the others beside them. */
function Figures({ trip }: { trip: Trip }) {
  const descent = Math.round(trip.descent ?? 0);
  // Of one day it would be the metres again
  const most = trip.days > 1 ? best(trip) : undefined;
  const rest = [
    [formatNumber(trip.days), t("trip.skiDays")],
    [trip.lift_rides ? formatNumber(trip.lift_rides) : "", t("stat.liftRides")],
    [most ? t("trip.metres", { metres: formatNumber(most[1]) }) : "", most ? t("trip.best", { date: formatDayMonth(most[0], "UTC") }) : ""],
  ].filter(([value]) => value);
  return (
    <section aria-label={t("stat.title")} className="@container mt-5 flex flex-wrap items-center gap-5 border-y border-border py-4">
      {descent > 0 && (
        <p className="border-r border-border pr-5 @max-[14rem]:border-r-0">
          <strong className="block text-4xl leading-none font-extrabold tracking-tight tabular-nums">{formatNumber(descent)}</strong>
          <span className="block pt-1.5 text-sm text-text-muted">{t("stat.descent")}</span>
        </p>
      )}
      <dl className="flex-1 space-y-1.5 text-sm @max-[14rem]:basis-full">
        {rest.map(([value, label]) => (
          <div key={label} className="flex flex-wrap items-baseline justify-between gap-x-3">
            <dt className="text-text-muted">{label}</dt>
            <dd className="ml-auto font-bold whitespace-nowrap tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/** Puts the new name on the screens that are stored, so that none shows the old one on the way to the server's answer. */
function useRename(id: number) {
  const client = useQueryClient();
  // The stored list was dropped (api/client.ts): read again at once, so that it is there without a signal
  const reread = () => void client.fetchQuery({ ...tripsQuery, staleTime: 0 }).catch(() => {});
  return useMutation({
    mutationFn: (name: string | null) => renameTrip(id, name),
    // Offline it fails at once instead of waiting for a connection
    networkMode: "always",
    onSuccess: async (trip) => {
      // A read that is under way must not put the old name back
      await client.cancelQueries({ queryKey: tripsQuery.queryKey });
      client.setQueryData(tripQuery(id).queryKey, trip);
      client.setQueryData(tripsQuery.queryKey, (before) => before?.map((row) => (row.id === id ? { ...row, name: trip.name } : row)));
      for (const ride of trip.rides) {
        client.setQueryData(dayQuery(ride.id).queryKey, (day) => (day?.trip ? { ...day, trip: { ...day.trip, name: trip.name } } : day));
      }
      void client.invalidateQueries({ queryKey: ["days"] });
      reread();
    },
    onError: (error) => {
      // Gone: the page says so once it has asked again
      if (!(error instanceof ApiError) || error.status !== 404) return;
      void client.invalidateQueries({ queryKey: ["days"] });
      reread();
    },
  });
}

function reason(error: unknown): string {
  if (!(error instanceof ApiError)) return t("trip.offline");
  if (error.status === 404) return t("trip.notFound");
  if (error.status === 422) return t("trip.refused");
  return t("trip.failed");
}

/** The field in the place of the name. `close` gets whether a name was saved. */
function RenameForm({ trip, close }: { trip: Trip; close: (saved: boolean) => void }) {
  const rename = useRename(trip.id);
  const [name, setName] = useState(tripName(trip));
  const [wrong, setWrong] = useState("");
  const field = useRef<HTMLInputElement>(null);
  const id = useId();
  const busy = rename.isPending;
  const problem = wrong || (rename.isError ? reason(rename.error) : "");
  useEffect(() => field.current?.focus(), []);
  const send = (value: string | null) => {
    if (!busy) rename.mutate(value, { onSuccess: () => close(true) });
  };
  function submit(event: FormEvent) {
    event.preventDefault();
    const typed = name.trim();
    // Counted as the server counts them
    const length = [...typed].length;
    const found = !VISIBLE.test(typed) ? t("trip.empty") : length > MOST_CHARACTERS ? t("trip.tooLong", { count: MOST_CHARACTERS }) : "";
    setWrong(found);
    if (found) {
      rename.reset();
      field.current?.focus();
      return;
    }
    // The automatic name left as it was stays automatic
    if (trip.name === null && typed === tripName(trip)) return close(false);
    send(typed);
  }
  return (
    <form
      onSubmit={submit}
      className="mt-2 rounded-xl border border-border-strong bg-bg-card p-[min(1rem,4vw)]"
    >
      <label htmlFor={id} className="block pb-1 text-sm font-semibold text-text-secondary">
        {t("trip.name")}
      </label>
      <input
        ref={field}
        id={id}
        value={name}
        onChange={(event) => {
          setName(event.target.value);
          setWrong("");
          if (rename.isError) rename.reset();
        }}
        onKeyDown={(event) => event.key === "Escape" && !busy && close(false)}
        autoComplete="off"
        aria-invalid={!!problem}
        aria-describedby={problem ? `${id}-wrong` : undefined}
        className="min-h-11 w-full min-w-0 rounded-lg border border-border-strong bg-bg-card px-3 text-base text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
      />
      <div role="alert">
        {problem && (
          <p id={`${id}-wrong`} className="pt-2 text-sm font-semibold" style={{ color: "var(--sl-danger-text)" }}>
            {problem}
          </p>
        )}
      </div>
      <div className="flex flex-wrap gap-3 pt-3">
        {/* Not disabled: it keeps the focus while it waits */}
        <button type="submit" className={`${action} aria-disabled:opacity-60`} aria-disabled={busy}>
          {busy ? t("trip.saving") : t("trip.save")}
        </button>
        <button type="button" className={secondary} disabled={busy} onClick={() => close(false)}>
          {t("trip.cancel")}
        </button>
      </div>
      {trip.name !== null && (
        <div className="mt-4 border-t border-border pt-2">
          <button type="button" className={`${link} text-sm`} disabled={busy} onClick={() => send(null)}>
            {t("trip.automatic")}
          </button>
          <p className="text-sm text-text-muted">{t("trip.automaticName", { name: tripName({ name: null, areas: trip.areas }) })}</p>
        </div>
      )}
    </form>
  );
}

function Name({ trip }: { trip: Trip }) {
  const [editing, setEditing] = useState(false);
  const [saved, setSaved] = useState(false);
  const pencil = useRef<HTMLButtonElement>(null);
  const wasOpen = useRef(false);
  useEffect(() => {
    // Back to where the field was opened from
    if (!editing && wasOpen.current) pencil.current?.focus();
    wasOpen.current = editing;
  }, [editing]);
  const title = tripName(trip);
  return (
    <>
      {/* With large text the pencil goes below, so that the name keeps the width */}
      <div className="flex flex-wrap items-start gap-x-2">
        {/* The page keeps its heading while the field is open */}
        <Heading title={title} className={editing ? "sr-only" : "max-w-[calc(100%-3.25rem)] min-w-[min(12rem,100%)] pt-2 text-[1.75rem] leading-snug font-extrabold tracking-tight"}>
          {title}
        </Heading>
        {!editing && (
          <button
            ref={pencil}
            type="button"
            aria-label={t("trip.rename")}
            onClick={() => {
              setSaved(false);
              setEditing(true);
            }}
            className="mt-2 flex size-11 shrink-0 items-center justify-center rounded-lg text-link focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link"
          >
            <svg aria-hidden="true" viewBox="0 0 24 24" className="size-6 fill-none stroke-current stroke-2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M4 20h4L19 9a2.8 2.8 0 0 0-4-4L4 16ZM13.500 6.500l4 4" />
            </svg>
          </button>
        )}
      </div>
      {editing && (
        <RenameForm
          trip={trip}
          close={(done) => {
            setSaved(done);
            setEditing(false);
          }}
        />
      )}
      <output className="sr-only">{saved && t("trip.saved")}</output>
    </>
  );
}

function Gone() {
  return (
    <Page>
      <Heading title={t("trip.notFound")} className={message}>
        {t("trip.notFound")}
      </Heading>
    </Page>
  );
}

export function TripPage() {
  const { id = "" } = useParams();
  return /^\d{1,15}$/.test(id) ? <TripView key={id} id={Number(id)} /> : <NotFoundPage />;
}

function TripView({ id }: { id: number }) {
  const query = useQuery(tripQuery(id));
  // Also over what was shown before: the id is another trip's no more
  if (query.error instanceof ApiError && query.error.status === 404) return <Gone />;
  // Wide in every state, so that nothing moves to the side as the trip arrives
  if (query.isPending) {
    return (
      <Page wide>
        <Loading />
      </Page>
    );
  }
  if (!query.data) {
    return (
      <Page wide>
        <Heading title={t("trip.heading")} className="text-2xl font-bold">
          {t("trip.heading")}
        </Heading>
        <Failed error={query.error} retry={() => void query.refetch()} texts={{}} />
      </Page>
    );
  }
  const trip = query.data;
  const fresh = newText(trip.new);
  // Without a name of its own the title says the areas already, up to two of them
  // A space that doesn't break before each dot: no line starts with one
  const areas = trip.name !== null || trip.areas.length > 2 ? trip.areas.map((area) => area.name).join("\u00a0· ") : "";
  const when = [formatDateRange(trip.start, trip.end), t("days.season", { season: trip.season.replace("-", "/") })];
  return (
    <Page wide>
      <div className={columns.narrow}>
        <div>
          <p className="text-sm text-text-muted">
            {areas && <span className="block font-semibold">{areas}</span>}
            <Dotted parts={when} />
          </p>
          <Name trip={trip} />
          {fresh && (
            <p className="pt-3 text-xl font-extrabold">
              <mark className="box-decoration-clone bg-new px-1.5 py-0.5 text-on-new">{fresh}</mark>
            </p>
          )}
          <Figures trip={trip} />
        </div>
        <div>
          <h2 className="pt-6 pb-2 text-xl font-bold @min-[56rem]:pt-0">{t("trip.days")}</h2>
          <ul className="rounded-xl border border-border bg-bg-card">
            {trip.rides.map((ride) => (
              <Row key={ride.id} day={ride} />
            ))}
          </ul>
        </div>
      </div>
    </Page>
  );
}
