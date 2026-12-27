/** Asked only while `polar` in `/me` isn't "off": without its setup the server has no such address. */
import { queryOptions, useMutation } from "@tanstack/react-query";
import { useRef } from "react";

import type { components } from "../generated/api";
import { api, ApiError, navigation } from "./client";

export type Polar = components["schemas"]["PolarOut"];
type Me = components["schemas"]["MeOut"];

/** Also false for an answer to `/me` that was stored before it said anything about Polar. */
export const offersPolar = (me: Me | undefined) => me?.polar === "available" || me?.polar === "connected";

export const polarQuery = queryOptions({
  queryKey: ["polar"],
  queryFn: async ({ signal }) => {
    const { data } = await api.GET("/api/v1/polar", { signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
  staleTime: 0,
  refetchOnWindowFocus: "always",
});

/** Polar isn't set up: nothing of it shows, whatever an older answer said. */
export const isOff = (error: unknown) => error instanceof ApiError && error.status === 404;

/** Sends the browser to Polar. `press` does nothing while that is under way. */
export function useConnectPolar() {
  // Set at once, so that a second tap doesn't send again before the page has shown the first
  const sending = useRef(false);
  const connect = useMutation({
    mutationFn: async () => {
      const { data } = await api.POST("/api/v1/polar/connect");
      if (!data) throw new Error("Empty response");
      navigation.assign(data.url);
    },
    // Offline it fails at once instead of waiting for a connection
    networkMode: "always",
    onError: () => {
      sending.current = false;
    },
  });
  return {
    press: () => {
      if (sending.current) return;
      sending.current = true;
      connect.mutate();
    },
    // Stays so on the way to Polar
    busy: connect.isPending || connect.isSuccess,
    error: connect.error,
  };
}

/** `days`: also delete the ski days from Polar. Without a connection the server only does that. */
export async function disconnectPolar(days: boolean): Promise<void> {
  await api.DELETE("/api/v1/polar", { params: { query: days ? { days: true } : {} } });
}

/** Asks for a look. If there was one too recently: the time from which the next is allowed, 0 if the server didn't say. */
export async function lookAtPolar(reason: "opened" | "button"): Promise<number | undefined> {
  let retryAfter = 0;
  try {
    await api.POST("/api/v1/polar/look", {
      body: { reason },
      fetch: async (request) => {
        const response = await globalThis.fetch(request);
        retryAfter = Number(response.headers.get("Retry-After")) || 0;
        return response;
      },
    });
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 429)) throw error;
    return retryAfter && Date.now() + retryAfter * 1000;
  }
  return undefined;
}
