import { useQuery } from "@tanstack/react-query";
import { Fragment, useMemo } from "react";
import { Link, useParams, useSearchParams } from "react-router";

import { allRiddenQuery, type AreaMap, areaMapQuery, type Ridden, seasonRiddenQuery } from "../api/areas";
import { lineDaysQuery } from "../api/days";
import { meQuery } from "../api/me";
import { NotFoundPage } from "../app/NotFoundPage";
import { action, Failed, Heading, link, Loading, message, Page } from "../app/ui";
import { DayList, useDayList } from "../days/DaysPage";
import { formatDate } from "../format";
import { beside, gradeOf, LiftSign, liftType, pisteName, PisteSign, schemeAt } from "../lines/signs";
import { t, tn } from "../messages";
import { isGone, NotCovered } from "./AreaPage";
import { MapFoot, useOsm } from "./MapProblem";
import { firstRidden, isPast, labelOf, periodOf, searchOf, when } from "./period";
import { joinLines, type Line, middle } from "./pistes";

type Kind = "lift" | "piste";

const NOTHING: Ridden = { days: 0, lifts: [], pistes: [], excluded_lift_types: [] };

/**
 * The lift or whole piste of the address, with its first day. A piste can be named by any of its ways. Lifts of a type
 * the user leaves out have a page too.
 */
function findLine(map: AreaMap, ridden: Ridden, kind: Kind, id: number) {
  const piste = kind === "piste" ? map.pistes.features.find((way) => way.id === id)?.properties.piste : undefined;
  const lines = joinLines(map, { ...ridden, excluded_lift_types: [] });
  return lines.find((line) => "lift" in line === (kind === "lift") && line.id === (piste ?? id));
}

/** The ways of the line on the map. */
const waysOf = (map: AreaMap, line: Line) =>
  "lift" in line
    ? map.lifts.features.filter((lift) => lift.id === line.id)
    : map.pistes.features.filter((way) => way.properties.piste === line.id);

/** The sign of the list, large. */
function Sign({ line, scheme }: { line: Line; scheme: ReturnType<typeof schemeAt> }) {
  return (
    // Smaller on a narrow phone: beside it, a long word of a name needs the room
    <span className="grid size-12 shrink-0 place-items-center sm:size-16">
      <span className="flex scale-150 sm:scale-200">
        {"lift" in line ? <LiftSign lift={line.lift} size="md" /> : <PisteSign piste={line.piste} scheme={scheme} size="md" />}
      </span>
    </span>
  );
}

/** The type of a lift; the grade of a piste, with a number that doesn't fit its sign. */
function subtitle(line: Line, scheme: ReturnType<typeof schemeAt>) {
  if ("lift" in line) return liftType(line.lift).text;
  const { text } = gradeOf(line.piste.difficulty, scheme);
  return beside(text ? t("line.grade", { grade: text }) : t("area.noGrade"), line.piste);
}

/** The sentence, which wraps after its "·" rather than inside a part. */
function Parts({ text }: { text: string }) {
  const parts = text.split(" · ");
  return parts.map((part, i) => (
    <Fragment key={part}>
      {i > 0 && " "}
      <span className="inline-block">{i < parts.length - 1 ? `${part} ·` : part}</span>
    </Fragment>
  ));
}

function LineView({ kind, areaId, id }: { kind: Kind; areaId: number; id: number }) {
  const [params] = useSearchParams();
  const current = useQuery(meQuery).data?.current_season;
  const asked = periodOf(params.get("season"), current);
  const map = useQuery(areaMapQuery(areaId));
  const all = useQuery(allRiddenQuery(areaId));
  useOsm();
  // A limited plan shows this season, as the list does
  const limited = all.data === null;
  const period = limited ? "this" : asked;
  const label = labelOf(period, current);
  const season = useQuery({ ...seasonRiddenQuery(areaId, label), enabled: label !== "" });
  const chosen = period ? season : all;
  const ridden = chosen.data ?? undefined;
  const line = useMemo(() => map.data && findLine(map.data, ridden ?? NOTHING, kind, id), [map.data, ridden, kind, id]);
  // A limited plan's days are those of its season without one being named
  const days = useDayList(lineDaysQuery(kind, line?.id ?? id, limited ? "" : label), line !== undefined && (period === "" || limited || label !== ""));

  if ((!map.data && isGone(map.error)) || (!chosen.data && isGone(chosen.error))) return <NotCovered />;
  // Back to the area in the same period
  const areaPath = `/areas/${areaId}${limited ? "" : searchOf(asked)}`;
  const up = { to: areaPath, label: map.data?.name ?? t("area.title") };
  // Nothing until the plan is known: its sentence would push the page down
  if (map.isPending || !all.isFetched) {
    return (
      <Page up={up}>
        <Loading />
      </Page>
    );
  }
  if (!map.data) {
    return (
      <Page up={up}>
        <Failed page error={map.error} retry={() => void map.refetch()} texts={{}} />
      </Page>
    );
  }
  const area = map.data.name;
  if (!line) {
    const text = t(kind === "lift" ? "line.noLift" : "line.noPiste", { area });
    return (
      <Page up={up}>
        <Heading title={text} className={message}>
          {text}
        </Heading>
        <Link className={link} to={areaPath}>
          {t("area.see")}
        </Link>
      </Page>
    );
  }

  const scheme = schemeAt(...middle(map.data.boundary));
  const name = "lift" in line ? (line.name ?? t("day.unnamedLift")) : pisteName(line.piste);
  const first = days.data?.pages[0];
  // The figures of the line and of its days come together, so that no sentence changes under the reader
  const ready = ridden && first ? { ridden, first, count: days.data!.pages.at(-1)!.count } : undefined;
  const error = !ridden && chosen.isError ? chosen.error : !first && days.isError ? days.error : undefined;
  const retry = () => {
    if (!ridden) void chosen.refetch();
    if (!first) void days.refetch();
  };
  // Of a piste up to half ridden, how much was
  const part = ready?.count && !line.firstRidden ? line.share : undefined;
  const sentence = ({ ridden: known, first: page, count }: NonNullable<typeof ready>) => {
    if (!count) return period ? t("line.noneSeason", { when: when(period) }) : t("line.none");
    const onDays = tn("line.days", count);
    if (part) {
      const share = t("area.share", { share: part });
      return period ? t("line.sharePisteSeason", { share, when: when(period), days: onDays }) : t("line.sharePiste", { share, days: onDays });
    }
    // The list's own date. A lift the list has none for (of a type that is left out) has the oldest day, if all
    // days are here
    const oldest = kind === "lift" && page.items.length === page.count ? page.items.at(-1)?.date : undefined;
    const date = line.firstRidden ?? oldest;
    if (!date) return period ? t("line.riddenOnDaysSeason", { when: when(period), days: onDays }) : t("line.riddenOnDays", { days: onDays });
    const since = firstRidden(period, date);
    const rides = known.lifts.find((lift) => kind === "lift" && lift.id === line.id)?.rides;
    if (rides !== undefined) return t("line.firstLift", { first: since, rides: tn("line.rides", rides), days: onDays });
    const text = t("line.firstPiste", { first: since, days: onDays });
    // Half a piste or less on an earlier day
    return line.started && line.started < date
      ? `${text} · ${t("line.firstPart", { date: formatDate(line.started, "UTC") })}`
      : text;
  };
  return (
    <Page up={up}>
      {/* The Day page counts all time: without this the numbers here would seem wrong */}
      {limited && <p className="pb-3 text-sm text-text-muted">{t("area.planLimit")}</p>}
      <div className="rounded-xl border border-border bg-bg-card">
        <div className="flex items-center gap-3 p-4 sm:gap-4">
          <Sign line={line} scheme={scheme} />
          <div className="min-w-0">
            <Heading title={name} className="text-xl leading-tight font-extrabold tracking-tight hyphens-auto sm:text-2xl">
              {name}
            </Heading>
            <p className="text-text-muted first-letter:uppercase">{subtitle(line, scheme)}</p>
          </div>
        </div>
        <div className="flex min-h-18 items-center gap-3 border-t border-border p-4">
          {ready ? (
            <>
              {/* Filled or empty, as the boxes of the area; a started piste is filled as far as it was ridden */}
              <span
                aria-hidden="true"
                data-box={part ? "part" : ready.count ? "ridden" : "left"}
                className={`flex size-7 shrink-0 flex-col justify-end overflow-hidden rounded-sm ${
                  ready.count && !part ? "bg-text-primary" : "border border-text-faint"
                }`}
              >
                {part && <span className="min-h-1 bg-text-primary" style={{ height: `${part}%` }} />}
              </span>
              <p data-figures className="leading-snug font-semibold tabular-nums sm:text-lg">
                <Parts text={sentence(ready)} />
              </p>
            </>
          ) : error ? (
            <Failed error={error} texts={{ plan: t("area.planLimit") }} retry={retry} />
          ) : (
            <output className="text-text-muted">{t("app.loading")}</output>
          )}
        </div>
      </div>
      {/* Replaces the address, so that Back still leads to where the page was opened from */}
      {period !== "" && !limited && (
        <p className="pt-1">
          <Link className={link} to={{ search: "" }} replace>
            {t("line.allTime")}
          </Link>
        </p>
      )}
      {ready && ready.count > 0 && <DayList query={days} area={areaId} />}
      {ready && !ready.count && (
        <Link className={`${action} mt-4 py-2`} to={areaPath}>
          {/* Nothing is left to ride in a season that is over */}
          {isPast(period) ? t("area.see") : t("day.whatsLeft", { area })}
        </Link>
      )}
      {/* Not while loading: the days would push it down */}
      {(ready || error) && <MapFoot problem={{ ways: waysOf(map.data, line) }} />}
    </Page>
  );
}

export function LinePage({ kind }: { kind: Kind }) {
  const { id = "", line = "" } = useParams();
  return /^\d{1,15}$/.test(id) && /^\d{1,15}$/.test(line) ? (
    <LineView key={`${kind}/${id}/${line}`} kind={kind} areaId={Number(id)} id={Number(line)} />
  ) : (
    <NotFoundPage />
  );
}
