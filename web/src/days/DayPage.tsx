import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";

import { type Day, dayQuery } from "../api/days";
import { tripName } from "../api/trips";
import { NotFoundPage } from "../app/NotFoundPage";
import { Failed, Heading, link, Loading, Page } from "../app/ui";
import { Up } from "../app/up";
import { formatDate, formatTime } from "../format";
import { t } from "../messages";
import { AreaProgress } from "./AreaProgress";
import { DayMap } from "./DayMap";
import { Medals } from "./Medals";
import { newText, plainText } from "./newText";
import { LiftRow, PisteRow, NewList, type Run } from "./signs";
import { Stats } from "./Stats";

/** One ride up and what followed, with the signs of the lifts and pistes. */
function RunItem({ run, timeZone }: { run: Run; timeZone: string }) {
  return (
    <li className="grid grid-cols-[2.75rem_1fr] gap-x-3 border-b border-border py-3 last:border-0 @max-[14rem]:grid-cols-1 @max-[14rem]:gap-y-2">
      <time dateTime={run.started_at} className="pt-0.5 text-sm text-text-muted tabular-nums">
        {formatTime(run.started_at, timeZone)}
      </time>
      <ul className="min-w-0 space-y-2">
        {run.lifts.map((lift, index) => (
          <LiftRow key={index} lift={lift} />
        ))}
        {run.pistes.filter((piste) => piste.listed !== false).map((piste, index) => (
          <PisteRow key={index} piste={piste} timeZone={timeZone} />
        ))}
      </ul>
    </li>
  );
}

/** The same mail as the current app's: the date and the rounded start point, nothing else. */
function requestMail(date: string, { lat, lon }: NonNullable<Day["uncovered_start"]>): string {
  const body = t("day.requestBody", { date, lat: lat.toFixed(2), lon: lon.toFixed(2) });
  return `mailto:contact@slopelog.com?subject=${encodeURIComponent(t("day.requestSubject"))}&body=${encodeURIComponent(body)}`;
}

const large = "pt-2 text-[1.75rem] leading-snug font-extrabold tracking-tight";

function Headline({ day, title }: { day: Day; title: string }) {
  const fresh = newText(day.new);
  const heading = (text: string) => (
    <Heading title={title} className={large}>
      {text}
    </Heading>
  );
  if (day.uncovered_start) {
    return (
      <>
        {heading(t("day.uncovered"))}
        <p className="pt-1">{t("day.uncoveredText")}</p>
        <a className={`${link} mr-4`} href={requestMail(day.date, day.uncovered_start)}>
          {t("day.request")}
        </a>
        <a className={link} href="/coverage/">
          {t("day.coverage")}
        </a>
      </>
    );
  }
  if (!day.processed) return heading(t("day.processing"));
  if (!day.runs.length) return heading(t("day.noRides"));
  if (!fresh) return heading(plainText(day));
  return (
    <Heading title={title} className={large}>
      <mark className="box-decoration-clone bg-new px-1.5 py-0.5 text-on-new">{fresh}</mark>
    </Heading>
  );
}

/** Saving the day as a picture and deleting it, which aren't part of the first load. */
function Actions({ day }: { day: Day }) {
  const part = useQuery({
    queryKey: ["screen", "day-actions"],
    queryFn: () => import("./DayActions"),
    staleTime: Infinity,
    gcTime: Infinity,
    structuralSharing: false,
    retry: false,
  });
  return part.data && <part.data.DayActions day={day} />;
}

export function DayPage() {
  const { id = "" } = useParams();
  return /^\d{1,15}$/.test(id) ? <DayView key={id} id={Number(id)} /> : <NotFoundPage />;
}

function DayView({ id }: { id: number }) {
  const query = useQuery(dayQuery(id));
  const [noMap, setNoMap] = useState(false);
  if (query.isPending) return <Loading />;
  if (!query.data) {
    return (
      <Page>
        <Up to="/" label={t("days.title")} />
        <Failed page error={query.error} retry={() => void query.refetch()} />
      </Page>
    );
  }
  const day = query.data;
  const areas = [...(day.area ? [day.area] : []), ...day.other_areas].map((area) => area.name);
  const date = formatDate(day.date, "UTC");
  const title = [date, ...(day.uncovered_start ? [t("day.uncoveredShort")] : areas)].join(" · ");
  const times = `${formatTime(day.started_at, day.time_zone)}–${formatTime(day.ended_at, day.time_zone)}`;
  const mapFailed = day.processed && noMap && <p className="py-1 text-sm text-text-muted">{t("map.failed")}</p>;
  return (
    <main className="relative mx-auto max-w-2xl wrap-anywhere">
      <Up to="/" label={t("days.title")} map />
      {day.processed && <DayMap day={day} onFail={setNoMap} />}
      {/* A sheet over the foot of the map */}
      <div className="relative rounded-t-2xl bg-bg-page px-4 pt-3 pb-12">
        <p className="text-sm text-text-muted">
          {areas.length > 0 && <span className="block font-semibold">{areas.join(" · ")}</span>}
          {[date, times, day.device].filter(Boolean).join(" · ")}
        </p>
        <Headline day={day} title={title} />
        {/* Names, boxes, figures and lines of a day that is still being analysed are not final */}
        {day.processed && day.runs.length > 0 && (
          <>
            <NewList day={day} />
            <AreaProgress day={day} />
          </>
        )}
        {day.processed && <Stats day={day} />}
        {!day.runs.length && mapFailed}
        <Medals badges={day.badges} />
        {day.runs.length > 0 && (
          <section aria-labelledby="runs" className="@container">
            <h2 id="runs" className="pt-8 pb-1 text-xl font-bold">
              {t("day.runs")}
            </h2>
            {mapFailed}
            <ol>
              {day.runs.map((run, index) => (
                <RunItem key={index} run={run} timeZone={day.time_zone} />
              ))}
            </ol>
          </section>
        )}
        <footer className="mt-8 border-t border-border pt-4 text-sm text-text-muted">
          {/* A single day is listed as a trip only once it has a name */}
          {day.trip && (day.trip.days > 1 || day.trip.name !== null) && (
            <p>
              <Link className={`${link} text-base`} to={`/trips/${day.trip.id}`}>
                {t("day.trip", { name: tripName(day.trip) })}
              </Link>
            </p>
          )}
          {day.season_pass_id !== null && (
            <p>
              <Link className={`${link} text-base`} to={`/passes/${day.season_pass_id}`}>
                {t("day.pass", { name: day.season_pass || t("next.aPass") })}
              </Link>
            </p>
          )}
          {day.corrected && <p>{t("day.corrected")}</p>}
          {day.processed && !day.uncovered_start && (
            <Link className={`${link} mr-4`} to={`/days/${day.id}/fix`}>
              {t("day.correct")}
            </Link>
          )}
          {day.strava_url && (
            <a className={`${link} font-bold`} href={day.strava_url} target="_blank" rel="noopener noreferrer">
              {t("day.strava")}
            </a>
          )}
          <Actions day={day} />
          <p className="pt-2">{t("day.osm")}</p>
        </footer>
      </div>
    </main>
  );
}
