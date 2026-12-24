import type { Season } from "../api/days";
import { formatNumber } from "../format";
import { t } from "../messages";

type Days = Season["line"]["now"];

const LEAD_DAYS = 3;
const TAIL_DAYS = 7;
const WIDTH = 320;
const HEIGHT = 72;

/** Last season's days that count in its figures: all of them without a day this season, whose line is in full. */
const counted = ({ line }: Season) => (line.now.length ? line.before_until : Infinity);

/** The first and the last day the line shows, counted from the start of a season. */
export function range(season: Season): [number, number] {
  const { now, before, end } = season.line;
  const days = [...now, ...before.filter((entry) => entry.day <= counted(season))].map((entry) => entry.day);
  const start = Math.min(...[...now, ...before].map((entry) => entry.day)) - LEAD_DAYS;
  const last = Math.max(...days);
  return [start, now.length ? Math.min(end, last + TAIL_DAYS) : last + TAIL_DAYS];
}

/**
 * The metres down, added up, as steps: [day, sum] from the first day shown to the last, of the days up to `until`.
 * With a 29 February in one season that day can lie one past the end: it is drawn at the end.
 */
export function steps(days: Days, [start, end]: [number, number], until = end): [number, number][] {
  const points: [number, number][] = [[start, 0]];
  let sum = 0;
  for (const { day, descent } of days) {
    if (day > until) break;
    points.push([Math.min(day, end), sum], [Math.min(day, end), (sum += descent)]);
  }
  points.push([end, sum]);
  return points;
}

const total = (points: [number, number][] | null) => points?.at(-1)?.[1] ?? 0;

export function SeasonLine({ season }: { season: Season }) {
  const bounds = range(season);
  const [start, end] = bounds;
  const now = season.line.now.length ? steps(season.line.now, bounds) : null;
  const before = season.before ? steps(season.line.before, bounds, counted(season)) : null;
  const top = Math.max(total(now), total(before), 1);
  const path = (points: [number, number][]) =>
    points
      .map(([day, sum], i) => {
        const x = ((day - start) / Math.max(end - start, 1)) * WIDTH;
        // Room for the stroke at the top and the bottom
        const y = HEIGHT - 2 - (sum / top) * (HEIGHT - 4);
        return `${i ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`;
      })
      .join("");
  const values = { now: formatNumber(total(now)), before: formatNumber(total(before)) };
  const name = now && before ? t("season.chart", values) : now ? t("season.chartNow", values) : t("season.chartBefore", values);
  return (
    <>
      <svg role="img" aria-label={name} viewBox={`0 0 ${WIDTH} ${HEIGHT}`} preserveAspectRatio="none" className="mt-2 block h-18 w-full">
        {before && <path data-line="before" d={path(before)} className="fill-none stroke-current stroke-2 text-text-muted" vectorEffect="non-scaling-stroke" />}
        {now && <path data-line="now" d={path(now)} className="fill-none stroke-current stroke-4 text-link" vectorEffect="non-scaling-stroke" />}
      </svg>
      <p aria-hidden="true" className="flex flex-wrap gap-x-4 pt-1 text-xs text-text-muted">
        {now && (
          <span className="flex items-center gap-1.5">
            <span className="h-1 w-4 rounded-full bg-link" />
            {t("season.thisLine")}
          </span>
        )}
        {before && (
          <span className="flex items-center gap-1.5">
            <span className="h-0.5 w-4 rounded-full bg-text-muted" />
            {t("season.lastLine")}
          </span>
        )}
      </p>
    </>
  );
}
