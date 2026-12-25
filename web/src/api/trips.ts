import { queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { t } from "../messages";
import { api } from "./client";
import { POLL_MS } from "./days";

export type TripRow = components["schemas"]["TripRow"];
export type Trip = components["schemas"]["TripOut"];
type Named = Pick<components["schemas"]["TripRef"], "name" | "areas">;

/** The user's own name; else the areas in the order visited, from three on "and 1 more". */
export function tripName({ name, areas }: Named): string {
  if (name !== null) return name;
  const [first, second, ...more] = areas.map((area) => area.name);
  if (first === undefined) return t("trips.unnamed");
  if (second === undefined) return first;
  if (!more.length) return t("list.and", { first, second });
  return t("trips.andMore", { first, second, count: more.length });
}

// Under "days": whatever reads the days again reads the trips too
export const tripsQuery = queryOptions({
  queryKey: ["days", "trips"],
  queryFn: async ({ signal }) => {
    const { data } = await api.GET("/api/v1/trips", { signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
  refetchOnWindowFocus: "always",
});

export const tripQuery = (id: number) =>
  queryOptions({
    queryKey: ["days", "trips", id],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/api/v1/trips/{trip_id}", { params: { path: { trip_id: id } }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    // As a day's page: asks again while one of the days is being analysed
    refetchInterval: (query) => (query.state.data?.rides.some((ride) => !ride.processed) ? POLL_MS : false),
    refetchOnWindowFocus: "always",
  });

/** `null`: the automatic name again. */
export async function renameTrip(id: number, name: string | null): Promise<Trip> {
  const { data } = await api.PATCH("/api/v1/trips/{trip_id}", { params: { path: { trip_id: id } }, body: { name } });
  if (!data) throw new Error("Empty response");
  return data;
}
