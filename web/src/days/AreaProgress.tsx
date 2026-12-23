import type { Day } from "../api/days";
import { link } from "../app/ui";
import { Boxes } from "../lines/Boxes";
import { t, tn } from "../messages";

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
  return (
    <section aria-labelledby="area" className="pt-7">
      <h2 id="area" className="text-xl font-bold">
        {t("area.soFar", { area: day.area.name })}
      </h2>
      <p className="pt-0.5 pb-3 text-text-secondary">{tn(fresh ? "area.progressNew" : "area.progress", total, { ridden, fresh })}</p>
      <Boxes ridden={ridden} total={total} fresh={fresh} />
      <a className={`${link} pt-1 font-semibold`} href={href}>
        {ridden < total ? tn("area.seeLeft", total - ridden) : t("area.see")}
      </a>
    </section>
  );
}
