import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { type Day, dayMapQuery, type DayMapData, mapConfigQuery } from "../api/days";
import { meQuery } from "../api/me";
import { t } from "../messages";
import { newLines } from "./newLines";

// Loaded on a day page only, and not after the data: the script is by far the largest part
const load = () => import("./drawMap");

/** The track with the ridden lines. The runs below it hold the same as text. */
export function DayMap({ day }: { day: Day }) {
  const lines = useQuery(dayMapQuery(day.id, day.processed));
  const config = useQuery(mapConfigQuery);
  const theme = useQuery(meQuery).data?.theme;
  const box = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    load().catch(() => setFailed(true));
  }, []);

  useEffect(() => {
    const container = box.current;
    if (!lines.data || !config.data || !container) return;
    let remove: (() => void) | undefined;
    const left = new AbortController();
    load()
      .then(async ({ drawMap }) => {
        const clean = await drawMap(container, day.runs, lines.data, config.data, theme === "dark", left.signal);
        if (left.signal.aborted) clean?.();
        else remove = clean;
      })
      // No WebGL2, or the script or its worker didn't load
      .catch(() => left.signal.aborted || setFailed(true));
    return () => {
      left.abort();
      remove?.();
    };
  }, [day.runs, lines.data, config.data, theme]);

  if (failed || (lines.isError && !lines.data) || (config.isError && !config.data)) {
    return <p className="py-3 text-sm text-text-muted">{t(day.runs.length ? "map.failed" : "map.failedNoRuns")}</p>;
  }
  if (lines.data && isEmpty(lines.data)) return null;
  return (
    <figure className="pb-1">
      <div ref={box} className="isolate h-72 overflow-hidden rounded-xl border border-border bg-bg-subtle sm:h-96" />
      {lines.data && <Legend day={day} lines={lines.data} />}
    </figure>
  );
}

const isEmpty = ({ track, lifts, pistes }: DayMapData) => !track.length && !lifts.length && !pistes.length;

/** The styles of the lines, only those that occur. */
function Legend({ day, lines }: { day: Day; lines: DayMapData }) {
  const fresh = newLines(day.runs);
  const isNew = [...lines.lifts.map((line) => fresh.lifts.has(line.id)), ...lines.pistes.map((line) => fresh.pistes.has(line.id))];
  return (
    <figcaption className="flex flex-wrap gap-x-4 pt-2 text-sm text-text-muted">
      {isNew.includes(true) && <Key line="h-2.5 rounded-full border-2 border-text-primary bg-accent-bg" text={t("map.new")} />}
      {isNew.includes(false) && <Key line="h-1.5 rounded-full bg-chart-1" text={t("map.ridden")} />}
      {lines.track.length > 0 && <Key line="border-t-2 border-dashed border-chart-6" text={t("map.track")} />}
    </figcaption>
  );
}

function Key({ line, text }: { line: string; text: string }) {
  return (
    <span className="inline-flex items-center gap-2">
      <span aria-hidden="true" className={`w-6 ${line}`} />
      {text}
    </span>
  );
}
