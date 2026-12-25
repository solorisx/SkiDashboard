import { queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api, ApiError } from "./client";

export type SeasonPass = components["schemas"]["SeasonPassOut"];
export type Money = components["schemas"]["MoneyOut"];
export type PassDetail = components["schemas"]["SeasonPassDetailOut"];
export type TicketDay = components["schemas"]["TicketDayOut"];
export type TicketDays = components["schemas"]["TicketDaysOut"];
export type PassIn = components["schemas"]["PassIn"];
export type Network = components["schemas"]["NetworkOut"];
export type Comparison = components["schemas"]["ComparisonOut"];
export type ComparisonRow = components["schemas"]["ComparisonRow"];
export type NextComparison = components["schemas"]["NextComparisonOut"];

/** The server's `CURRENCIES`. */
export const CURRENCIES = ["CHF", "EUR", "USD", "GBP", "JPY", "CNY"];

export const passesQuery = queryOptions({
  queryKey: ["passes"],
  queryFn: async ({ signal }) => {
    const { data } = await api.GET("/api/v1/passes", { signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
  // A pass changed in the current app shows on the way back
  refetchOnWindowFocus: "always",
});

export const passQuery = (id: number) =>
  queryOptions({
    queryKey: ["passes", id],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/api/v1/passes/{pass_id}", { params: { path: { pass_id: id } }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    refetchOnWindowFocus: "always",
  });

/** The days no pass covers; an empty season is all time. */
export const ticketDaysQuery = (season: string) =>
  queryOptions({
    queryKey: ["passes", "without", season],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/api/v1/ticket-days", { params: { query: { season } }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    refetchOnWindowFocus: "always",
  });

export type SeasonCost = components["schemas"]["CostOut"];

/** What a season cost. Under "passes": every write of a pass or a price reads it again. */
export const costQuery = (season: string) =>
  queryOptions({
    queryKey: ["passes", "cost", season],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/api/v1/recap/cost", { params: { query: { season } }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    // A day deleted or corrected changes it too, and doesn't read "passes" again
    staleTime: 0,
    refetchOnWindowFocus: "always",
  });

/** What a season would have cost with other passes. */
export const comparisonQuery = (season: string) =>
  queryOptions({
    queryKey: ["passes", "comparison", season],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/api/v1/pass-comparison", { params: { query: { season } }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    refetchOnWindowFocus: "always",
  });

/** What next season would cost. `search`: "basis" and "days", as in the address of the page. */
export const nextSeasonQuery = (search: string) =>
  queryOptions({
    queryKey: ["passes", "next", search],
    queryFn: async ({ signal }) => {
      const asked = new URLSearchParams(search);
      const query = { basis: asked.get("basis") ?? "", days: asked.getAll("days") };
      const { data } = await api.GET("/api/v1/pass-comparison/next", { params: { query }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    refetchOnWindowFocus: "always",
  });

export type PriceChange = { areaId: number; season: string; price: components["schemas"]["MoneyIn"] | null };

/** The user's own day ticket of an area for a season; without a `price` it is removed. */
export async function saveTicketPrice({ areaId, season, price }: PriceChange) {
  const params = { path: { area_id: areaId, season } };
  if (price) await api.PUT("/api/v1/ticket-prices/{area_id}/{season}", { params, body: price });
  else await api.DELETE("/api/v1/ticket-prices/{area_id}/{season}", { params });
}

/** Every network, the same for all users. */
export const networksQuery = queryOptions({
  queryKey: ["networks"],
  queryFn: async ({ signal }) => {
    const { data } = await api.GET("/api/v1/networks", { signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
});

/** Adds a pass, or changes the one with `id`. Answers its id. */
export async function savePass(id: number | undefined, body: PassIn) {
  if (id === undefined) {
    const { data } = await api.POST("/api/v1/passes", { body });
    if (!data) throw new Error("Empty response");
    return data.id;
  }
  await api.PUT("/api/v1/passes/{pass_id}", { params: { path: { pass_id: id } }, body });
  return id;
}

/** The passes deleted since the app was loaded: the history may still lead to their pages. */
export const deleted = new Set<number>();

/** A pass that is gone already counts as deleted. */
export async function deletePass(id: number) {
  try {
    await api.DELETE("/api/v1/passes/{pass_id}", { params: { path: { pass_id: id } } });
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 404)) throw error;
  }
  deleted.add(id);
}
