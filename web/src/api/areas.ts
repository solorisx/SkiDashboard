import { queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api, ApiError } from "./client";

export type Area = components["schemas"]["AreaOut"];
export type Totals = components["schemas"]["TotalsOut"];
export type AreaMap = components["schemas"]["AreaMapOut"];
export type Ridden = components["schemas"]["RiddenOut"];
export type Next = components["schemas"]["NextOut"];
export type MostRidden = components["schemas"]["MostRiddenOut"];

/** The areas of one season, or of all time when `season` is empty. */
async function fetchAreas(season: string, signal: AbortSignal) {
  const { data } = await api.GET("/api/v1/areas", { params: { query: season ? { season } : {} }, signal });
  if (!data) throw new Error("Empty response");
  return data;
}

/** All time; `null` when the plan has no all time. Asked for first also for a season: it tells which plan this is. */
export const allAreasQuery = queryOptions({
  queryKey: ["areas", "all"],
  queryFn: async ({ signal }) => {
    try {
      return await fetchAreas("", signal);
    } catch (error) {
      if (error instanceof ApiError && error.code === "plan_limit") return null;
      throw error;
    }
  },
  // A day imported or corrected in the current app shows on the way back
  refetchOnWindowFocus: "always",
});

export const seasonAreasQuery = (season: string) =>
  queryOptions({
    queryKey: ["areas", "season", season],
    queryFn: ({ signal }) => fetchAreas(season, signal),
    refetchOnWindowFocus: "always",
  });

/** What a typed text looks for: nothing below two characters. Counted as the server counts them. */
export function searched(text: string): string {
  const characters = [...text.trim()].slice(0, 100);
  return characters.length < 2 ? "" : characters.join("");
}

async function fetchTotals(season: string, signal: AbortSignal) {
  const { data } = await api.GET("/api/v1/areas/totals", { params: { query: season ? { season } : {} }, signal });
  if (!data) throw new Error("Empty response");
  return data;
}

/** As `allAreasQuery`: `null` when the plan has no all time. Under `["areas"]`, so both are refetched together. */
export const allTotalsQuery = queryOptions({
  queryKey: ["areas", "totals", "all"],
  queryFn: async ({ signal }) => {
    try {
      return await fetchTotals("", signal);
    } catch (error) {
      if (error instanceof ApiError && error.code === "plan_limit") return null;
      throw error;
    }
  },
  refetchOnWindowFocus: "always",
});

export const seasonTotalsQuery = (season: string) =>
  queryOptions({
    queryKey: ["areas", "totals", "season", season],
    queryFn: ({ signal }) => fetchTotals(season, signal),
    refetchOnWindowFocus: "always",
  });

async function fetchMostRidden(season: string, signal: AbortSignal) {
  const { data } = await api.GET("/api/v1/areas/most-ridden", { params: { query: season ? { season } : {} }, signal });
  if (!data) throw new Error("Empty response");
  return data;
}

/** As `allAreasQuery`: `null` when the plan has no all time. */
export const allMostRiddenQuery = queryOptions({
  queryKey: ["areas", "most-ridden", "all"],
  queryFn: async ({ signal }) => {
    try {
      return await fetchMostRidden("", signal);
    } catch (error) {
      if (error instanceof ApiError && error.code === "plan_limit") return null;
      throw error;
    }
  },
  refetchOnWindowFocus: "always",
});

export const seasonMostRiddenQuery = (season: string) =>
  queryOptions({
    queryKey: ["areas", "most-ridden", "season", season],
    queryFn: ({ signal }) => fetchMostRidden(season, signal),
    refetchOnWindowFocus: "always",
  });

/** The area's lifts and pistes: names, types and grades. The same for every user. */
export const areaMapQuery = (id: number) =>
  queryOptions({
    queryKey: ["areas", id, "map"],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/api/v1/areas/{area_id}/map", { params: { path: { area_id: id } }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    refetchOnWindowFocus: "always",
  });

async function fetchRidden(id: number, season: string, signal: AbortSignal) {
  const query = season ? { season } : {};
  const { data } = await api.GET("/api/v1/areas/{area_id}/ridden", { params: { path: { area_id: id }, query }, signal });
  if (!data) throw new Error("Empty response");
  return data;
}

/** As `allAreasQuery`: `null` when the plan has no all time. */
export const allRiddenQuery = (id: number) =>
  queryOptions({
    queryKey: ["areas", id, "ridden", "all"],
    queryFn: async ({ signal }) => {
      try {
        return await fetchRidden(id, "", signal);
      } catch (error) {
        if (error instanceof ApiError && error.code === "plan_limit") return null;
        throw error;
      }
    },
    refetchOnWindowFocus: "always",
  });

export const seasonRiddenQuery = (id: number, season: string) =>
  queryOptions({
    queryKey: ["areas", id, "ridden", "season", season],
    queryFn: ({ signal }) => fetchRidden(id, season, signal),
    refetchOnWindowFocus: "always",
  });

/** Where to go on `date`: the areas a pass covers that day, else those visited. `season` empty is all time. */
async function fetchNext(date: string, season: string, signal: AbortSignal) {
  const query = season ? { date, season } : { date };
  const { data } = await api.GET("/api/v1/areas/next", { params: { query }, signal });
  if (!data) throw new Error("Empty response");
  return data;
}

/** As `allAreasQuery`: `null` when the plan has no all time. */
export const allNextQuery = (date: string) =>
  queryOptions({
    queryKey: ["areas", "next", date, "all"],
    queryFn: async ({ signal }) => {
      try {
        return await fetchNext(date, "", signal);
      } catch (error) {
        if (error instanceof ApiError && error.code === "plan_limit") return null;
        throw error;
      }
    },
    refetchOnWindowFocus: "always",
  });

export const seasonNextQuery = (date: string, season: string) =>
  queryOptions({
    queryKey: ["areas", "next", date, "season", season],
    queryFn: ({ signal }) => fetchNext(date, season, signal),
    refetchOnWindowFocus: "always",
  });
