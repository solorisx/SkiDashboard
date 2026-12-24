import { queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api } from "./client";

export type SeasonPass = components["schemas"]["SeasonPassOut"];
export type Money = components["schemas"]["MoneyOut"];
export type PassDetail = components["schemas"]["SeasonPassDetailOut"];
export type TicketDay = components["schemas"]["TicketDayOut"];
export type TicketDays = components["schemas"]["TicketDaysOut"];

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

export type PriceChange = { areaId: number; season: string; price: components["schemas"]["MoneyIn"] | null };

/** The user's own day ticket of an area for a season; without a `price` it is removed. */
export async function saveTicketPrice({ areaId, season, price }: PriceChange) {
  const params = { path: { area_id: areaId, season } };
  if (price) await api.PUT("/api/v1/ticket-prices/{area_id}/{season}", { params, body: price });
  else await api.DELETE("/api/v1/ticket-prices/{area_id}/{season}", { params });
}
