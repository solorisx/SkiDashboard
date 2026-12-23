import { Link } from "react-router";

import type { Day } from "../api/days";
import { link } from "../app/ui";
import { Boxes } from "../lines/Boxes";
import { t, tn } from "../messages";

/** One box per lift of the area: ridden, new on this day (yellow), still to ride (empty). The sentence says the same. */
export function AreaProgress({ day }: { day: Day }) {
  if (!day.area) return null;
  const to = `/areas/${day.area.id}`;
  if (!day.area_lifts) {
    return (
      <Link className={`${link} mt-2 font-semibold`} to={to}>
        {t("day.whatsLeft", { area: day.area.name })}
      </Link>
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
      <Link className={`${link} pt-1 font-semibold`} to={to}>
        {ridden < total ? tn("area.seeLeft", total - ridden) : t("area.see")}
      </Link>
    </section>
  );
}
