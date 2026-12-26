import { Link } from "react-router";

import type { Day } from "../api/days";
import { link } from "../app/ui";
import { Boxes } from "../lines/Boxes";
import { t, tn } from "../messages";

/**
 * One box per lift of the area: ridden on this day, new on it (yellow), ridden only before, still to ride (empty).
 * The words say the same.
 */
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
  const { ridden, total, new: fresh, today } = day.area_lifts;
  // A day stored before the answer had ``today`` says what was new in the one sentence
  const older = today == null;
  return (
    <section aria-labelledby="area" className="pt-7">
      <h2 id="area" className="text-xl font-bold">
        {t("area.soFar", { area: day.area.name })}
      </h2>
      <p className="flex flex-wrap justify-between gap-x-4 pt-0.5 pb-3 text-text-secondary">
        <span>{tn(older && fresh ? "area.progressNew" : "area.progress", total, { ridden, fresh })}</span>
        {!!today && <span className="font-bold text-ridden">{t(fresh ? "area.todayNew" : "area.today", { today, fresh })}</span>}
      </p>
      <Boxes ridden={ridden} total={total} fresh={fresh} today={today ?? undefined} />
      <Link className={`${link} pt-1 font-semibold`} to={to}>
        {ridden < total ? tn("area.seeLeft", total - ridden) : t("area.see")}
      </Link>
    </section>
  );
}
