import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { type Day, dayMapQuery, type DayMapData, mapConfigQuery } from "../api/days";
import { meQuery } from "../api/me";
import { reportError } from "../app/errorReport";

// Loaded on a day page only, and not after the data: the script is by far the largest part
const load = () => import("./drawMap");

/** How long the lines may take, with their data and scripts. Slow tiles don't count. */
export const WAIT_MS = 15_000;

/** Without WebGL2 no space is kept for a map that can't come. */
function canDraw() {
  const gl = document.createElement("canvas").getContext("webgl2");
  gl?.getExtension("WEBGL_lose_context")?.loseContext();
  return Boolean(gl);
}

/**
 * The day as a piste map at the top of the page. The new list and the runs below it hold the same as text.
 * `onFail` tells the page whether to say that there is no map.
 */
export function DayMap({ day, onFail }: { day: Day; onFail: (failed: boolean) => void }) {
  const lines = useQuery(dayMapQuery(day.id));
  const config = useQuery(mapConfigQuery);
  const theme = useQuery(meQuery).data?.theme;
  const box = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(() => !canDraw());
  const [drawn, setDrawn] = useState(false);
  const [timedOut, setTimedOut] = useState(false);

  // A day without anything to draw has no map, and nothing has failed
  const empty = Boolean(lines.data && isEmpty(lines.data));
  // A request that has failed stays failed until it brings data: a refetch, as on focus, would show the box again
  const lost = [lines, config].some((query) => !query.data && query.errorUpdateCount > 0);
  const broken = !empty && (failed || timedOut || lost);
  // Until the data has been asked for, the day may turn out to have nothing to draw: nothing to say yet
  const report = broken && (Boolean(lines.data) || lines.errorUpdateCount > 0 || timedOut);
  const waiting = !empty && !drawn && !report;

  useEffect(() => {
    if (!failed) load().catch(() => setFailed(true));
  }, [failed]);

  useEffect(() => onFail(report), [report, onFail]);

  // A script, a request or a worker that never answers would leave an empty box at the top of the page
  useEffect(() => {
    if (!waiting) return;
    let timer = 0;
    // A hidden tab may be slowed down or not draw at all: the time starts over, also when it is shown again
    const wait = () => {
      clearTimeout(timer);
      timer = window.setTimeout(() => (document.hidden ? wait() : setTimedOut(true)), WAIT_MS);
    };
    wait();
    document.addEventListener("visibilitychange", wait);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", wait);
    };
  }, [waiting]);

  useEffect(() => {
    const container = box.current;
    if (broken || !lines.data || !config.data || !container) return;
    let remove: (() => void) | undefined;
    let left = false;
    load()
      .then(({ drawMap }) => {
        if (left) return;
        remove = drawMap(
          container,
          day.runs,
          day.time_zone,
          lines.data,
          config.data,
          theme === "dark",
          () => setFailed(true),
          () => setDrawn(true),
        );
      })
      // The script didn't load, or the map couldn't be made
      .catch((error: unknown) => {
        if (left) return;
        reportError(error);
        setFailed(true);
      });
    return () => {
      left = true;
      remove?.();
    };
  }, [day.runs, day.time_zone, lines.data, config.data, theme, broken]);

  if (empty || broken) return null;
  // The sheet below covers the last 20 px. On a small window the map gives way: the news stays on the first screen
  return <div ref={box} className="hero isolate -mb-5 h-[clamp(13rem,min(46svh,100svh-22.5rem),26rem)] overflow-hidden bg-bg-subtle" />;
}

const isEmpty = ({ track, lifts, pistes }: DayMapData) => !track.length && !lifts.length && !pistes.length;
