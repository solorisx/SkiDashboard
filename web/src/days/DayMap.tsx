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
  const lines = useQuery(dayMapQuery(day.id));
  const config = useQuery(mapConfigQuery);
  const theme = useQuery(meQuery).data?.theme;
  const box = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    load().catch(() => setFailed(true));
  }, []);

  useEffect(() => {
    const container = box.current;
    if (failed || !lines.data || !config.data || !container) return;
    let remove: (() => void) | undefined;
    let left = false;
    load()
      .then(({ drawMap }) => {
        if (!left) remove = drawMap(container, day.runs, lines.data, config.data, theme === "dark", () => setFailed(true));
      })
      // No WebGL2, or the script didn't load
      .catch(() => left || setFailed(true));
    return () => {
      left = true;
      remove?.();
    };
  }, [day.runs, lines.data, config.data, theme, failed]);

  const broken = failed || (lines.isError && !lines.data) || (config.isError && !config.data);
  if (!broken && lines.data && isEmpty(lines.data)) return <p className="pb-1 text-sm text-text-muted">{t("map.empty")}</p>;
  // The box and the legend keep their height, so that nothing below them jumps
  const size = "h-72 max-h-[75svh] rounded-xl border border-border bg-bg-subtle sm:h-96";
  return (
    <figure className="pb-1">
      {broken ? (
        <p className={`${size} grid place-items-center p-4 text-center text-sm text-text-muted`}>
          {t(day.runs.length ? "map.failed" : "map.failedNoRuns")}
        </p>
      ) : (
        <div ref={box} className={`${size} isolate overflow-hidden`} />
      )}
      <figcaption className="flex min-h-7 flex-wrap gap-x-4 pt-2 text-sm text-text-muted">
        {!broken && lines.data && <Legend day={day} lines={lines.data} />}
      </figcaption>
    </figure>
  );
}

const isEmpty = ({ track, lifts, pistes }: DayMapData) => !track.length && !lifts.length && !pistes.length;

/** The styles of the lines, only those that occur. */
function Legend({ day, lines }: { day: Day; lines: DayMapData }) {
  const fresh = newLines(day.runs);
  const isNew = [...lines.lifts.map((line) => fresh.lifts.has(line.id)), ...lines.pistes.map((line) => fresh.pistes.has(line.id))];
  return (
    <>
      {isNew.includes(true) && <Key line="h-2.5 rounded-full border-2 border-text-primary bg-accent-bg" text={t("map.new")} />}
      {isNew.includes(false) && <Key line="h-1.5 rounded-full bg-chart-1" text={t("map.ridden")} />}
      {lines.track.length > 0 && <Key line="border-t-2 border-dashed border-chart-6" text={t("map.track")} />}
    </>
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
