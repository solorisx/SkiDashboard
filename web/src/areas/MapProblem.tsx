import { queryOptions, useQuery } from "@tanstack/react-query";

import { reloadOnceAnswered } from "../api/client";
import { link } from "../app/ui";
import type { Way } from "../map/osm";
import { t } from "../messages";

// The addresses are built by a module that is fetched when an area or a line is first shown, not with the app
const osmModule = queryOptions({
  queryKey: ["screen", "osm"],
  queryFn: () => import("../map/osm"),
  staleTime: Infinity,
  gcTime: Infinity,
  structuralSharing: false,
  retry: false,
});

/** Starts the fetch with the page's own data; a later page tries again after a failure. */
export const useOsm = () => useQuery(osmModule);

/** What is to report: a line of these ways, or something missing at this point. */
export type Problem = { ways: Way[] } | { at: number[] };

/** A link to openstreetmap.org, in a new tab, saying so to screen readers. Without an address it only keeps its room. */
function External({ href, text }: { href: string | undefined; text: string }) {
  return (
    <a className={href ? link : `${link} invisible`} href={href} target="_blank" rel="noopener noreferrer">
      {text} <span className="sr-only">{t("osm.newTab")}</span>
    </a>
  );
}

/**
 * Where to report what is wrong or missing on the map: a note there, and for a line also its way, if OpenStreetMap has
 * one. All but the addresses is there at once, so that nothing moves when they arrive.
 */
function MapProblem({ problem }: { problem: Problem }) {
  const osm = useOsm();
  const line = "ways" in problem;
  const hasWay = line && problem.ways.some((way) => way.properties.osm_way);
  const place = osm.data && (line ? osm.data.placeOf(problem.ways) : { way: null, at: problem.at });
  // Another import first; if the browser keeps its failure, a reload
  const retry = async () => {
    if (!(await osm.refetch()).data) await reloadOnceAnswered();
  };
  return (
    <div className="pb-3">
      <p>
        <strong className="font-semibold text-text-primary">{t(line ? "osm.wrong" : "osm.missing")}</strong> {t("osm.why")}
      </p>
      <div className="relative flex flex-col items-start sm:flex-row sm:flex-wrap sm:gap-x-6">
        {hasWay && <External href={place?.way ? osm.data!.wayUrl(place.way) : undefined} text={t("osm.see")} />}
        <External href={place && osm.data!.noteUrl(place.at, line ? 17 : 14)} text={t("osm.note")} />
        {/* Also while it is tried again: gone meanwhile, it would drop the focus to the page */}
        {!osm.data && osm.errorUpdateCount > 0 && (
          <button type="button" className={`${link} absolute top-0 left-0`} onClick={() => void retry()}>
            {t("osm.retry")}
          </button>
        )}
      </div>
      {hasWay && problem.ways.length > 1 && <p>{t("osm.longest", { count: problem.ways.length })}</p>}
    </div>
  );
}

/** The foot of the page of an area or a line: where to report what is wrong on the map, above the credits. */
export function MapFoot({ problem }: { problem: Problem | false }) {
  return (
    <footer className="mt-8 border-t border-border pt-4 text-sm text-text-muted">
      {problem && <MapProblem problem={problem} />}
      <p>{t("day.osm")}</p>
    </footer>
  );
}
