import type { UseQueryResult } from "@tanstack/react-query";
import { useCallback, useEffect, useRef } from "react";

import type { MapConfig } from "../api/days";
import { MapBox } from "../map/MapBox";
import type { CheckData, drawCheck } from "./drawCheck";

// Loaded on this page only: with the map's library it is by far the largest part
const load = () => import("./drawCheck");

type Query = Pick<UseQueryResult, "data" | "errorUpdateCount">;

/** The track and the pistes near it. A tap on a line chooses its way; the lists of the page can do the same. */
export function CheckMap({
  queries,
  data,
  chosen,
  onTap,
  onFail,
}: {
  queries: [Query, ...Query[]];
  /** Missing until everything is there. Keep it the same between renders: another one makes a new map */
  data: CheckData | undefined;
  chosen: number | undefined;
  onTap: (way: number) => void;
  onFail: (failed: boolean) => void;
}) {
  const handle = useRef<ReturnType<typeof drawCheck>>(undefined);
  const latest = useRef({ chosen, onTap });
  useEffect(() => {
    latest.current = { chosen, onTap };
  }, [chosen, onTap]);
  useEffect(() => {
    if (chosen !== undefined) handle.current?.light(chosen);
  }, [chosen]);

  const draw = useCallback(
    ({ drawCheck }: Awaited<ReturnType<typeof load>>, container: HTMLElement, config: MapConfig, dark: boolean, fail: () => void, drawn: () => void) => {
      const made = drawCheck(container, { data: data!, config, dark, onTap: (way) => latest.current.onTap(way) }, fail, drawn);
      if (latest.current.chosen !== undefined) made.light(latest.current.chosen);
      handle.current = made;
      return () => {
        handle.current = undefined;
        made.remove();
      };
    },
    [data],
  );
  return <MapBox load={load} queries={queries} ready={Boolean(data)} empty={data?.pistes.length === 0} draw={draw} onFail={onFail} />;
}
