import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api } from "./client";

export type DayRow = components["schemas"]["DayRow"];
export type Season = components["schemas"]["SeasonOut"];
export type Day = components["schemas"]["DayOut"];
export type DayMapData = components["schemas"]["DayMapOut"];
export type PisteCheck = components["schemas"]["PisteCheckOut"];
export type MapConfig = components["schemas"]["MapConfigOut"];

const PAGE_SIZE = 50;
export const POLL_MS = 5000;

/** The user's days, newest first; with a filter, only those of one lift or piste. */
const listQuery = (queryKey: readonly unknown[], filter: { season?: string; area_id?: number; lift_id?: number; piste_id?: number } = {}) =>
  infiniteQueryOptions({
    queryKey,
    queryFn: async ({ pageParam, signal }) => {
      const query = { page: pageParam, page_size: PAGE_SIZE, ...filter };
      const { data } = await api.GET("/api/v1/days", { params: { query }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    initialPageParam: 1,
    getNextPageParam: (last, _pages, page) => (page * PAGE_SIZE < last.count ? page + 1 : undefined),
  });

export const daysQuery = listQuery(["days"]);

/** The days assigned to an area; with a `season`, only those of that season. */
export const areaDaysQuery = (id: number, season = "") =>
  listQuery(season ? ["days", "area", id, season] : ["days", "area", id], { area_id: id, ...(season && { season }) });

/** The days of one line; with a `season`, only those of that season. */
export const lineDaysQuery = (kind: "lift" | "piste", id: number, season = "") =>
  listQuery(season ? ["days", kind, id, season] : ["days", kind, id], {
    ...(kind === "lift" ? { lift_id: id } : { piste_id: id }),
    ...(season && { season }),
  });

// Under "days": whatever reads the days again reads the season again too
export const seasonQuery = queryOptions({
  queryKey: ["days", "season"],
  queryFn: async ({ signal }) => {
    const { data } = await api.GET("/api/v1/season", { signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
  // A new day changes the comparison
  refetchOnWindowFocus: "always",
});

/** One season on its own page, or with "all" all of them. Under "days" as well. */
export const recapQuery = (season: string) =>
  queryOptions({
    queryKey: ["days", "recap", season],
    queryFn: async ({ signal }) => {
      const query = season === "all" ? {} : { season };
      const { data } = await api.GET("/api/v1/recap", { params: { query }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    refetchOnWindowFocus: "always",
  });

/** The seasons with a ski day, newest first. */
export const seasonsQuery = queryOptions({
  queryKey: ["days", "seasons"],
  queryFn: async ({ signal }) => {
    const { data } = await api.GET("/api/v1/seasons", { signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
  refetchOnWindowFocus: "always",
});

export const dayQuery = (id: number) =>
  queryOptions({
    queryKey: ["days", id],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/api/v1/days/{day_id}", { params: { path: { day_id: id } }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    // Asks again while the day is being analysed; not while the page is hidden
    refetchInterval: (query) => (query.state.data?.processed === false ? POLL_MS : false),
    // A correction made in the current app shows on the way back
    refetchOnWindowFocus: "always",
  });

export const dayMapQuery = (id: number) =>
  queryOptions({
    queryKey: ["days", id, "map"],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/api/v1/days/{day_id}/map", { params: { path: { day_id: id } }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    refetchOnWindowFocus: "always",
  });

/** Why the pistes near the track are on the day or not. For staff; the server takes a few seconds for it. */
export const pisteCheckQuery = (id: number) =>
  queryOptions({
    queryKey: ["days", id, "piste-check"],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/api/v1/days/{day_id}/piste-check", { params: { path: { day_id: id } }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    // Dropped with the page: a correction, on another one, changes the answer
    gcTime: 0,
    // Not worked out again on the way back from OpenStreetMap
    refetchOnWindowFocus: false,
  });

export const mapConfigQuery = queryOptions({
  queryKey: ["map-config"],
  queryFn: async ({ signal }) => {
    const { data } = await api.GET("/api/v1/map-config", { signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
  staleTime: Infinity,
});

export async function deleteDay(id: number) {
  await api.DELETE("/api/v1/days/{day_id}", { params: { path: { day_id: id } } });
}
