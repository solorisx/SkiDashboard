import { Link } from "react-router";

import { formatDate, formatDayMonth, formatNumber } from "../format";
import type { components } from "../generated/api";
import { t } from "../messages/season";

type Best = components["schemas"]["BestDay"];

const label = (kind: Best["kind"]) => t(`recap.best.${kind}`);

/** The record days, each leading to its day. With `year` the dates say it, as over several seasons. */
export function BestDays({ best, year }: { best: Best[] | undefined; year?: boolean }) {
  // An answer a device stored before has none
  if (!best?.length) return null;
  return (
    <section aria-labelledby="recap-best">
      <h2 id="recap-best" className="pt-7 pb-2 text-lg font-bold">
        {t("recap.best")}
      </h2>
      {/* As many beside each other as there is room for: one with large text on a phone */}
      <ul className="grid grid-cols-[repeat(auto-fit,minmax(min(8.5rem,100%),1fr))] gap-3">
        {best.map((record) => (
          <li key={record.kind} className="@container">
            <Link to={`/days/${record.day_id}`} className="flex h-full flex-col rounded-xl border border-border bg-bg-card px-4 py-3 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link">
              {/* Not wider than its tile, also with large text */}
              <b className="text-[min(1.875rem,19cqw)] leading-tight tabular-nums">
                {record.kind === "descent" ? t("recap.metres", { metres: formatNumber(record.value) }) : formatNumber(record.value)}
              </b>
              <span className="pb-2 text-sm font-semibold">{label(record.kind)}</span>
              <span className="mt-auto text-link underline">{(year ? formatDate : formatDayMonth)(record.date, "UTC")}</span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
