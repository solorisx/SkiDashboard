import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";

import { type Day, dayQuery } from "../api/days";
import { NotFoundPage } from "../app/NotFoundPage";
import { Failed, Heading, link, Loading, Page } from "../app/ui";
import { formatDate, formatNumber, formatTime } from "../format";
import { t, tn } from "../messages";
import { DayMap } from "./DayMap";
import { newText } from "./newText";

type Run = Day["runs"][number];
type Lift = Run["lifts"][number];
type Piste = Run["pistes"][number];

const DIFFICULTY = {
  novice: { dot: "bg-diff-easy", black: false, text: t("difficulty.novice") },
  easy: { dot: "bg-diff-intermediate", black: false, text: t("difficulty.easy") },
  intermediate: { dot: "bg-diff-advanced", black: false, text: t("difficulty.intermediate") },
  advanced: { dot: "bg-diff-expert", black: true, text: t("difficulty.advanced") },
  expert: { dot: "bg-diff-expert", black: true, text: t("difficulty.expert") },
};
const isGrade = (value: string | null): value is keyof typeof DIFFICULTY => value !== null && value in DIFFICULTY;

const liftName = (lift: Lift) => lift.name ?? t("day.unnamedLift");
const pisteName = (piste: Piste) => piste.name ?? piste.ref ?? t("day.unnamedPiste");

const NAMES_SHOWN = 5;

/** The first few names; "and 1 more" would be no shorter than the name. */
function shortList(all: string[]): string {
  if (all.length <= NAMES_SHOWN + 1) return all.join(t("list.separator"));
  const names = all.slice(0, NAMES_SHOWN).join(t("list.separator"));
  return t("day.andMore", { names, count: all.length - NAMES_SHOWN });
}

/** One name per flagged ride, like the counts: two lines can share a name. The run list has them all. */
function Names({ day, flag }: { day: Day; flag: "is_new_ever" | "is_new_season" }) {
  const pistes = day.runs.flatMap((run) => run.pistes.filter((piste) => piste[flag]).map(pisteName));
  const lifts = day.runs.flatMap((run) => run.lifts.filter((lift) => lift[flag]).map(liftName));
  return (
    <>
      {pistes.length > 0 && <p className="pt-1">{t("day.pisteNames", { names: shortList(pistes) })}</p>}
      {lifts.length > 0 && <p className="pt-1">{t("day.liftNames", { names: shortList(lifts) })}</p>}
    </>
  );
}

function Marker({ ride }: { ride: Lift | Piste }) {
  if (ride.is_new_ever) return <b className="rounded-full bg-accent-bg px-2 py-0.5 text-xs font-bold text-on-primary">{t("day.new")}</b>;
  if (ride.is_new_season)
    return <span className="rounded-full border border-border-strong px-2 py-0.5 text-xs font-normal text-text-secondary">{t("day.newSeason")}</span>;
  return null;
}

function PisteItem({ piste }: { piste: Piste }) {
  const grade = isGrade(piste.difficulty) ? DIFFICULTY[piste.difficulty] : undefined;
  return (
    <li className="flex gap-2 text-text-secondary">
      {/* Beside the first line of a long name. In dark, black sits on a light sign: on the card it would look empty */}
      <span aria-hidden="true" className={`mt-1 grid size-4 shrink-0 place-items-center rounded-xs ${grade?.black ? "dark:bg-text-primary" : ""}`}>
        <span className={`size-3 rounded-full ${grade?.dot ?? "bg-border-strong"} ${grade?.black ? "dark:size-2" : ""}`} />
      </span>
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

function Headline({ day, title }: { day: Day; title: string }) {
  const headline = newText(day.new);
  const heading = (className: string, text: string) => (
    <Heading title={title} className={`${className} font-bold`}>
      {text}
    </Heading>
  );
  if (day.uncovered_start) {
    return (
      <>
        {heading("text-2xl", t("day.uncovered"))}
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
  if (!day.processed) return heading("text-2xl", t("day.processing"));
  if (!day.runs.length) return heading("text-2xl", t("day.noRides"));
  if (headline) {
    return (
      <>
        {heading("text-3xl", headline)}
        <div className="text-text-secondary">
          <Names day={day} flag="is_new_ever" />
        </div>
      </>
    );
  }
  const { lifts, pistes } = day.new_in_season;
  return (
    <>
      {heading("text-2xl", t("day.nothingNew"))}
      {lifts + pistes > 0 && (
        <>
          <p className="pt-1 font-semibold">{t("day.seasonFirsts")}</p>
          <Names day={day} flag="is_new_season" />
        </>
      )}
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
        <Failed page error={query.error} retry={() => void query.refetch()} />
      </Page>
    );
  }
  const day = query.data;
  const areas = [...(day.area ? [day.area] : []), ...day.other_areas].map((area) => area.name);
  const date = formatDate(day.date, "UTC");
  const title = [date, ...(day.uncovered_start ? [t("day.uncoveredShort")] : areas)].join(" · ");
  const facts = [
    `${formatTime(day.started_at, day.time_zone)}–${formatTime(day.ended_at, day.time_zone)}`,
    ...(day.lift_rides ? [tn("day.liftRides", day.lift_rides)] : []),
    ...(day.descent ? [t("day.descent", { metres: formatNumber(day.descent) })] : []),
  ];
  return (
    <Page>
      {back}
      <p className="pb-1 text-text-muted">
        {[date, ...areas].join(" · ")}
      </p>
      <Headline day={day} title={title} />
      <p className="pt-2 pb-3 text-sm text-text-muted">{facts.join(" · ")}</p>
      {/* Lines of a day that is still being analysed are not final */}
      {day.processed && <DayMap day={day} />}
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
