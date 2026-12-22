import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";

import { type Day, dayQuery } from "../api/days";
import { NotFoundPage } from "../app/NotFoundPage";
import { Failed, link, Loading, Page } from "../app/ui";
import { formatDate, formatNumber, formatTime } from "../format";
import { t, tn } from "../messages";
import { newText } from "./newText";

type Run = Day["runs"][number];
type Lift = Run["lifts"][number];
type Piste = Run["pistes"][number];

const DIFFICULTY = {
  novice: { dot: "bg-diff-easy", text: t("difficulty.novice") },
  easy: { dot: "bg-diff-intermediate", text: t("difficulty.easy") },
  intermediate: { dot: "bg-diff-advanced", text: t("difficulty.intermediate") },
  advanced: { dot: "bg-diff-expert dark:border-text-muted", text: t("difficulty.advanced") },
  expert: { dot: "bg-diff-expert dark:border-text-muted", text: t("difficulty.expert") },
};
const isGrade = (value: string | null): value is keyof typeof DIFFICULTY => value !== null && value in DIFFICULTY;

const liftName = (lift: Lift) => lift.name ?? t("day.unnamedLift");
const pisteName = (piste: Piste) => piste.name ?? piste.ref ?? t("day.unnamedPiste");

/** One name per flagged ride, pistes before lifts like the counts: two lines can share a name. */
function names(day: Day, flag: "is_new_ever" | "is_new_season"): string[] {
  return [
    ...day.runs.flatMap((run) => run.pistes.filter((piste) => piste[flag]).map(pisteName)),
    ...day.runs.flatMap((run) => run.lifts.filter((lift) => lift[flag]).map(liftName)),
  ];
}

function Marker({ ride }: { ride: Lift | Piste }) {
  if (ride.is_new_ever) return <b className="rounded-full bg-accent-bg px-2 py-0.5 text-xs text-on-primary">{t("day.new")}</b>;
  if (ride.is_new_season)
    return <span className="rounded-full border border-border-strong px-2 py-0.5 text-xs text-text-secondary">{t("day.newSeason")}</span>;
  return null;
}

function PisteItem({ piste }: { piste: Piste }) {
  const grade = isGrade(piste.difficulty) ? DIFFICULTY[piste.difficulty] : undefined;
  return (
    <li className="flex gap-2 text-text-secondary">
      {/* Beside the first line of a long name */}
      <span aria-hidden="true" className={`mt-1.5 size-3 shrink-0 rounded-full border border-border-strong ${grade?.dot ?? "bg-border-strong"}`} />
      <span className="flex min-w-0 flex-wrap items-center gap-x-2">
        <span>{pisteName(piste)}</span>
        {grade && <span className="text-xs text-text-muted">{grade.text}</span>}
        <Marker ride={piste} />
      </span>
    </li>
  );
}

function RunItem({ run, timeZone }: { run: Run; timeZone: string }) {
  return (
    <li className="flex gap-3 border-b border-border px-4 py-3 last:border-0">
      <time dateTime={run.started_at} className="w-11 shrink-0 pt-0.5 text-sm text-text-muted tabular-nums">
        {formatTime(run.started_at, timeZone)}
      </time>
      <ul className="min-w-0 flex-1 space-y-1">
        {run.lifts.map((lift, index) => (
          <li key={index} className="flex flex-wrap items-center gap-x-2 font-semibold">
            <span>{liftName(lift)}</span>
            <Marker ride={lift} />
            {!lift.recorded && <span className="text-xs font-normal text-text-muted">{t("day.notRecorded")}</span>}
          </li>
        ))}
        {run.pistes.map((piste, index) => (
          <PisteItem key={index} piste={piste} />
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

function Headline({ day }: { day: Day }) {
  const headline = newText(day.new);
  const season = names(day, "is_new_season");
  if (day.uncovered_start) {
    return (
      <>
        <h1 className="text-2xl font-bold">{t("day.uncovered")}</h1>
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
  if (!day.processed) return <h1 className="text-2xl font-bold">{t("day.processing")}</h1>;
  if (!day.runs.length) return <h1 className="text-2xl font-bold">{t("day.noRides")}</h1>;
  if (headline) {
    return (
      <>
        <h1 className="text-3xl font-bold">{headline}</h1>
        <p className="pt-1 text-text-secondary">{names(day, "is_new_ever").join(t("list.separator"))}</p>
      </>
    );
  }
  return (
    <>
      <h1 className="text-2xl font-bold">{t("day.nothingNew")}</h1>
      {season.length > 0 && <p className="pt-1">{t("day.seasonFirsts", { names: season.join(t("list.separator")) })}</p>}
      {day.area && (
        <a className={link} href={`/activities/skiarea/${day.area.id}/`}>
          {t("day.whatsLeft", { area: day.area.name })}
        </a>
      )}
    </>
  );
}

export function DayPage() {
  const { id = "" } = useParams();
  return /^\d{1,15}$/.test(id) ? <DayView key={id} id={Number(id)} /> : <NotFoundPage />;
}

function DayView({ id }: { id: number }) {
  const query = useQuery(dayQuery(id));
  if (query.isPending) return <Loading />;
  const back = (
    <Link className={link} to="/">
      {t("day.back")}
    </Link>
  );
  if (!query.data) {
    return (
      <Page>
        {back}
        <Failed error={query.error} retry={() => void query.refetch()} />
      </Page>
    );
  }
  const day = query.data;
  const facts = [
    `${formatTime(day.started_at, day.time_zone)}–${formatTime(day.ended_at, day.time_zone)}`,
    ...(day.lift_rides ? [tn("day.liftRides", day.lift_rides)] : []),
    ...(day.descent ? [t("day.descent", { metres: formatNumber(day.descent) })] : []),
  ];
  return (
    <Page>
      {back}
      <p className="pb-1 text-text-muted">
        {[formatDate(day.date, "UTC"), ...(day.area ? [day.area] : []).concat(day.other_areas).map((area) => area.name)].join(" · ")}
      </p>
      <Headline day={day} />
      <p className="pt-2 pb-3 text-sm text-text-muted">{facts.join(" · ")}</p>
      {day.runs.length > 0 && (
        <section aria-labelledby="runs">
          <h2 id="runs" className="pt-5 pb-2 text-lg font-semibold">
            {t("day.runs")}
          </h2>
          <ol className="rounded-xl border border-border bg-bg-card">
            {day.runs.map((run, index) => (
              <RunItem key={index} run={run} timeZone={day.time_zone} />
            ))}
          </ol>
        </section>
      )}
      {day.badges.length > 0 && (
        <section aria-labelledby="badges">
          <h2 id="badges" className="pt-5 pb-2 text-lg font-semibold">
            {t("day.badges")}
          </h2>
          <ul className="flex flex-wrap gap-2">
            {day.badges.map((badge, index) => (
              <li key={index} className="rounded-lg border border-border bg-bg-card px-3 py-1.5 text-sm">
                {badge.name} <span className="text-text-muted">{t(`rarity.${badge.rarity}`)}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
      <footer className="pt-5 text-sm text-text-muted">
        {day.season_pass && <p className="text-base text-text-primary">{t("day.pass", { name: day.season_pass })}</p>}
        {day.corrected && <p>{t("day.corrected")}</p>}
        <a className={`${link} mr-4`} href={`/activities/${day.id}/`}>
          {t("day.correct")}
        </a>
        {day.strava_url && (
          <a className={`${link} font-bold`} href={day.strava_url} target="_blank" rel="noopener noreferrer">
            {t("day.strava")}
          </a>
        )}
        <p>{t("day.osm")}</p>
      </footer>
    </Page>
  );
}
