import { useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import { type MapConfig, mapConfigQuery } from "../api/days";
import { reportError } from "../app/errorReport";
import { useTheme } from "../app/theme";

/** How long the lines may take, with their data and scripts. Slow tiles don't count. */
export const WAIT_MS = 15_000;

/** Without WebGL2 no space is kept for a map that can't come. */
function canDraw() {
  const gl = document.createElement("canvas").getContext("webgl2");
  gl?.getExtension("WEBGL_lose_context")?.loseContext();
  return Boolean(gl);
}

type Query = Pick<UseQueryResult, "data" | "errorUpdateCount">;

type Props<Module> = {
  /** Loads the script of the map, which is by far the largest part; keep it the same between renders */
  load: () => Promise<Module>;
  /** The requests of what is drawn; the first tells whether it has been asked for */
  queries: [Query, ...Query[]];
  /** All that is drawn is there */
  ready: boolean;
  /** There is nothing to draw: no map, and nothing has failed */
  empty: boolean;
  /** Draws into `container` and returns the clean-up. A new function makes a new map */
  draw: (
    module: Module,
    container: HTMLElement,
    config: MapConfig,
    dark: boolean,
    fail: () => void,
    drawn: () => void,
  ) => () => void;
  /** Tells the page whether to say that there is no map */
  onFail: (failed: boolean) => void;
  /** Lies over the map, and goes with it */
  children?: ReactNode;
};

/** A map at the top of a page. Gives up without WebGL2, on a failed script, request or worker, and after 15 s. */
export function MapBox<Module>({ load, queries, ready, empty, draw, onFail, children }: Props<Module>) {
  const config = useQuery(mapConfigQuery);
  const theme = useTheme();
  const box = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(() => !canDraw());
  const [drawn, setDrawn] = useState(false);
  const [timedOut, setTimedOut] = useState(false);

  // A request that has failed stays failed until it brings data: a refetch, as on focus, would show the box again
  const lost = [...queries, config].some((query) => !query.data && query.errorUpdateCount > 0);
  const broken = !empty && (failed || timedOut || lost);
  // Until the data has been asked for, it may turn out to have nothing to draw: nothing to say yet
  const report = broken && (Boolean(queries[0].data) || queries[0].errorUpdateCount > 0 || timedOut);
  const waiting = !empty && !drawn && !report;

  // Through the cache, so that what is loaded ahead of a tap (app/onDemand.tsx) waits for the map's script
  const client = useQueryClient();
  const script = useId();
  useEffect(() => {
    if (failed) return;
    const queryKey = ["screen", "map", script];
    client.fetchQuery({ queryKey, queryFn: () => load().then(() => true), gcTime: 0, retry: false }).catch(() => setFailed(true));
  }, [failed, load, client, script]);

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
    if (broken || !ready || !config.data || !container) return;
    let remove: (() => void) | undefined;
    let left = false;
    Promise.all([load(), import("./worker").then((worker) => worker.loadWorker())])
      .then(([module]) => {
        if (left) return;
        remove = draw(module, container, config.data, theme === "dark", () => setFailed(true), () => setDrawn(true));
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
  }, [load, draw, ready, config.data, theme, broken]);

  if (empty || broken) return null;
  // The sheet below covers the last 20 px. On a small window the map gives way: the news stays on the first screen
  const map = <div ref={box} className="hero isolate -mb-5 h-[clamp(13rem,min(46svh,100svh-22.5rem),26rem)] overflow-hidden bg-bg-subtle" />;
  // With something over it the box has a parent. A page always does so or never: the map is not made anew
  return children === undefined ? (
    map
  ) : (
    <div className="relative">
      {map}
      {children}
    </div>
  );
}
