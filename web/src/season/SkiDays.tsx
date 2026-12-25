import type { CSSProperties } from "react";
import { Link } from "react-router";

import { formatDayMonth, formatNumber } from "../format";
import type { components } from "../generated/api";
import { t } from "../messages/season";

type SkiDate = components["schemas"]["RecapDate"];

// Plain dates, so UTC. en-GB: "14 February 2026"
const long = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
const longMonth = new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric", timeZone: "UTC" });

/** "14 February 2026, Musterberg, 22 new" */
const fullName = ({ date, area, new: count }: SkiDate) =>
  [long.format(new Date(date)), area, count > 0 && t("recap.dayNew", { count: formatNumber(count) })]
    .filter(Boolean)
    .join(t("list.separator"));

// 44 px, and larger only where the text is: more days beside each other with large text. Not classes: the styles
// are part of the first load
const size = "max(44px, 2em)";
const mark = "relative flex items-center justify-center rounded-lg border border-transparent text-sm font-bold tabular-nums focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
const swatch = "flex size-3.5 shrink-0 items-center justify-center rounded border border-border-strong text-on-new";

/** Tells a day with something new without its colour; a border, so that it stays where colours are forced. In px: it
 * stays clear of the number with large text */
function Sign({ style }: { style?: CSSProperties }) {
  return <span aria-hidden="true" data-sign="" className="rounded-full" style={{ border: "3px solid", ...style }} />;
}

function Legend({ color, text, sign }: { color: string; text: string; sign?: boolean }) {
  return (
    <span className="flex items-center gap-2">
      <span aria-hidden="true" className={`${swatch} ${color}`}>
        {sign && <Sign />}
      </span>
      {text}
    </span>
  );
}

/** The ski days of a season, a row for each month with one; every day leads to its page. */
export function SkiDays({ dates }: { dates: SkiDate[] | null | undefined }) {
  // An answer a device stored before has none
  if (!dates?.length) return null;
  const months = new Map<string, SkiDate[]>();
  for (const day of dates) {
    const month = day.date.slice(0, 7);
    months.set(month, [...(months.get(month) ?? []), day]);
  }
  return (
    <section aria-labelledby="recap-dates" className="@container mt-4 rounded-xl border border-border bg-bg-card px-3 pb-3">
      <h2 id="recap-dates" className="sr-only">
        {t("recap.dates")}
      </h2>
      {[...months].map(([month, days]) => (
        // The month stands above its days where there is no room beside them, as with large text
        <div key={month} className="flex items-baseline gap-2 border-b border-border py-3 @max-[14rem]:flex-col">
          <span aria-hidden="true" data-month="" className="min-w-11 shrink-0 text-sm font-bold text-text-muted">
            {formatDayMonth(`${month}-01`, "UTC").slice(2)}
          </span>
          <ul aria-label={longMonth.format(new Date(`${month}-01`))} className="flex min-w-0 flex-1 flex-wrap gap-1.5">
            {days.map((day) => (
              <li key={day.date}>
                <Link to={`/days/${day.day_id}`} style={{ width: size, height: size }} aria-label={fullName(day)} className={`${mark} ${day.new ? "bg-new text-on-new" : "bg-text-primary text-bg-card"}`}>
                  {Number(day.date.slice(8))}
                  {day.new > 0 && <Sign style={{ position: "absolute", bottom: "4px" }} />}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      ))}
      <p className="flex flex-wrap gap-x-5 gap-y-1 pt-3 text-xs text-text-muted">
        <Legend color="bg-new" sign text={t("recap.legendNew")} />
        <Legend color="bg-text-primary" text={t("recap.legendDay")} />
      </p>
    </section>
  );
}
