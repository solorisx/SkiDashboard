import { useParams } from "react-router";

import { NotFoundPage } from "../app/NotFoundPage";
import { OnDemand, type PARTS } from "../app/onDemand";
import { t } from "../messages";

const screenOf = (id: number) => (check: Awaited<ReturnType<typeof PARTS.check>>) => <check.CheckPage id={id} />;

// `part` is on the route's element so that a start on its address asks for the screen early (app/onDemand.tsx). No title
// until the screen is there: for most users there is none (CheckPage)
export function CheckRoute({ part }: { part: "check" }) {
  const { id = "" } = useParams();
  if (!/^\d{1,15}$/.test(id)) return <NotFoundPage />;
  return <OnDemand key={id} part={part} up={{ to: `/days/${id}`, label: t("fix.back") }} show={screenOf(Number(id))} />;
}
