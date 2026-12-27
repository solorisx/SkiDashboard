import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";

import { type Day, dayQuery } from "../api/days";
import { meQuery } from "../api/me";
import { tripName } from "../api/trips";
import { NotFoundPage } from "../app/NotFoundPage";
import { Failed, Heading, link, Loading, Page, secondary } from "../app/ui";
import { Up } from "../app/up";
import { formatDate, formatTime } from "../format";
import { textPane } from "../map/panes";
import { t } from "../messages";
import { AreaProgress } from "./AreaProgress";
import { DayActions, Picture } from "./DayActions";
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

export function DayPage() {
  const { id = "" } = useParams();
  return /^\d{1,15}$/.test(id) ? <DayView key={id} id={Number(id)} /> : <NotFoundPage />;
}

function DayView({ id }: { id: number }) {
  const query = useQuery(dayQuery(id));
  // Asked for by the app itself
  const staff = useQuery({ ...meQuery, enabled: false }).data?.flags.staff;
  const [noMap, setNoMap] = useState(false);
  if (query.isPending) {
    return (
      <Page up={{ to: "/", label: t("days.title") }}>
        <Loading />
      </Page>
    );
  }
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
  // Nothing comes between the figures and the foot
  const bare = day.processed && !day.runs.length && !day.badges.length && !mapFailed;
  return (
    <main className="relative mx-auto max-w-2xl wrap-anywhere">
      <Up to="/" label={t("days.title")} map />
      {day.processed && <DayMap day={day} onFail={setNoMap} />}
      {/* A sheet over the foot of the map, or beside it */}
      <div className={`${textPane} pt-3`}>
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
        {day.processed && <Picture day={day} />}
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
        {/* The figures end in a line of their own: nothing between it and this one, only one shows */}
        <footer className={`mt-8 border-t pt-4 text-sm text-text-muted ${bare ? "border-transparent" : "border-border"}`}>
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
          <div className="flex flex-wrap items-center gap-x-4 pt-2 empty:hidden">
            {day.processed && !day.uncovered_start && (
              <Link className={`${secondary} text-base text-text-primary`} to={`/days/${day.id}/fix`}>
                {t("day.correct")}
              </Link>
            )}
            {staff && day.processed && !day.uncovered_start && (
              <Link className={`${link} text-base`} to={`/days/${day.id}/pistes`}>
                {t("day.missing")}
              </Link>
            )}
            {day.strava_url && (
              <a className={`${link} font-bold`} href={day.strava_url} target="_blank" rel="noopener noreferrer">
                {t("day.strava")}
              </a>
            )}
          </div>
          <p className="pt-4">{t("day.osm")}</p>
          <DayActions day={day} />
        </footer>
      </div>
    </main>
  );
}
