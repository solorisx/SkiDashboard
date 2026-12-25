import { useParams } from "react-router";

import { NotFoundPage } from "../app/NotFoundPage";
import { OnDemand, type PARTS } from "../app/onDemand";
import { t } from "../messages";

const screenOf = (id: number) => (fix: Awaited<ReturnType<typeof PARTS.fix>>) => <fix.FixPage id={id} />;

// `part` is on the route's element so that a start on its address asks for the screen early (app/onDemand.tsx)
export function FixRoute({ part }: { part: "fix" }) {
  const { id = "" } = useParams();
  if (!/^\d{1,15}$/.test(id)) return <NotFoundPage />;
  const up = { to: `/days/${id}`, label: t("fix.back") };
  return <OnDemand key={id} part={part} title={t("day.correct")} up={up} show={screenOf(Number(id))} />;
}
