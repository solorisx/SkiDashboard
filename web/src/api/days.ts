import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api } from "./client";

export type DayRow = components["schemas"]["DayRow"];
export type Day = components["schemas"]["DayOut"];
export type DayMapData = components["schemas"]["DayMapOut"];
export type MapConfig = components["schemas"]["MapConfigOut"];

const PAGE_SIZE = 50;
export const POLL_MS = 5000;

export const daysQuery = infiniteQueryOptions({
  queryKey: ["days"],
  queryFn: async ({ pageParam, signal }) => {
    const { data } = await api.GET("/api/v1/days", { params: { query: { page: pageParam, page_size: PAGE_SIZE } }, signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
  initialPageParam: 1,
  getNextPageParam: (last, _pages, page) => (page * PAGE_SIZE < last.count ? page + 1 : undefined),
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

/** `processed` is part of the key: the lines of a day that was still being analysed are asked for again. */
export const dayMapQuery = (id: number, processed: boolean) =>
  queryOptions({
    queryKey: ["days", id, "map", processed],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/api/v1/days/{day_id}/map", { params: { path: { day_id: id } }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    refetchOnWindowFocus: "always",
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
