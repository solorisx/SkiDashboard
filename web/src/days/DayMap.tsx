import { useQuery } from "@tanstack/react-query";
import { useCallback } from "react";

import { type Day, dayMapQuery, type DayMapData, type MapConfig } from "../api/days";
import { MapBox } from "../map/MapBox";

// Loaded on a day page only, and not after the data: the script is by far the largest part
const load = () => import("./drawMap");

export { WAIT_MS } from "../map/MapBox";

/**
 * The day as a piste map at the top of the page. The new list and the runs below it hold the same as text.
 * `onFail` tells the page whether to say that there is no map.
 */
export function DayMap({ day, onFail }: { day: Day; onFail: (failed: boolean) => void }) {
  const lines = useQuery(dayMapQuery(day.id));
  const draw = useCallback(
    (
      { drawMap }: Awaited<ReturnType<typeof load>>,
      container: HTMLElement,
      config: MapConfig,
      dark: boolean,
      fail: () => void,
      drawn: () => void,
    ) => drawMap(container, day.runs, day.time_zone, lines.data!, config, dark, fail, drawn),
    [day.runs, day.time_zone, lines.data],
  );
  return (
    <MapBox
      load={load}
      queries={[lines]}
      ready={Boolean(lines.data)}
      // A day without anything to draw has no map, and nothing has failed
      empty={Boolean(lines.data && isEmpty(lines.data))}
      draw={draw}
      onFail={onFail}
    />
  );
}

const isEmpty = ({ track, lifts, pistes }: DayMapData) => !track.length && !lifts.length && !pistes.length;
