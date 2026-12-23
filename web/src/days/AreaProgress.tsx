import type { Day } from "../api/days";
import { link } from "../app/ui";
import { t, tn } from "../messages";

const MOST_BOXES = 200; // two areas in the world have more lifts

/** Few lifts: one row of large boxes. More: full rows of smaller ones. */
function grid(total: number) {
  const [perRow, box] = total <= 15 ? [15, "h-7 rounded-sm"] : total <= 60 ? [20, "h-4 rounded-xs"] : [30, "h-2 rounded-[1px]"];
  return { columns: Math.ceil(total / Math.ceil(total / perRow)), box, gap: total <= 60 ? "gap-1" : "gap-[3px]" };
}

/** One box per lift of the area: ridden, new on this day (yellow), still to ride (empty). The sentence says the same. */
export function AreaProgress({ day }: { day: Day }) {
  if (!day.area) return null;
  const href = `/activities/skiarea/${day.area.id}/`;
  if (!day.area_lifts) {
    return (
      <a className={`${link} mt-2 font-semibold`} href={href}>
        {t("day.whatsLeft", { area: day.area.name })}
      </a>
    );
  }
  const { ridden, total, new: fresh } = day.area_lifts;
  const { columns, box, gap } = grid(total);
  const width = (count: number) => ({ width: `${(count / total) * 100}%` });
  return (
    <section aria-labelledby="area" className="pt-7">
      <h2 id="area" className="text-xl font-bold">
        {t("area.soFar", { area: day.area.name })}
      </h2>
      <p className="pt-0.5 pb-3 text-text-secondary">{tn(fresh ? "area.progressNew" : "area.progress", total, { ridden, fresh })}</p>
      {total <= MOST_BOXES ? (
        <div aria-hidden="true" className={`grid ${gap}`} style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}>
          {Array.from({ length: total }, (_, i) => (
            <span
              key={i}
              data-box={i < ridden - fresh ? "ridden" : i < ridden ? "new" : "left"}
              className={`${box} ${i < ridden - fresh ? "bg-text-primary" : i < ridden ? "bg-new ring-1 ring-text-primary dark:ring-new" : "border border-text-faint"}`}
            />
          ))}
        </div>
      ) : (
        <div aria-hidden="true" className="flex h-7 overflow-hidden rounded-sm border border-text-faint">
          <span className="bg-text-primary" style={width(ridden - fresh)} />
          {fresh > 0 && <span className="min-w-1.5 bg-new" style={width(fresh)} />}
        </div>
      )}
      <a className={`${link} pt-1 font-semibold`} href={href}>
        {ridden < total ? tn("area.seeLeft", total - ridden) : t("area.see")}
      </a>
    </section>
  );
}
