import { queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api } from "./client";

export type Rides = components["schemas"]["RidesOut"];
export type AddedRide = components["schemas"]["AddedRideOut"];
export type FixRun = components["schemas"]["RidesRun"];
export type Ride = components["schemas"]["RideOut"];
export type RunPiste = components["schemas"]["RunPisteOut"];
export type NearbyLift = components["schemas"]["NearbyLiftOut"];
export type AddRide = components["schemas"]["AddRideIn"];
export type ChangeRide = components["schemas"]["EditRideIn"];
export type NearbyPiste = components["schemas"]["NearbyPisteOut"];
export type AddPiste = components["schemas"]["AddPisteIn"];
export type SwapPiste = components["schemas"]["SwapPisteIn"];

// Not under "days": after a write its answer is the data, and only the rest is fetched again
export const ridesKey = (dayId: number) => ["rides", dayId] as const;

export const ridesQuery = (dayId: number) =>
  queryOptions({
    queryKey: ridesKey(dayId),
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/api/v1/days/{day_id}/rides", { params: { path: { day_id: dayId } }, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
    // A correction made elsewhere shows on the way back
    refetchOnWindowFocus: "always",
  });

/** The lifts near the start of a run, nearest first. */
export const nearbyQuery = (dayId: number, runId: number) =>
  queryOptions({
    queryKey: [...ridesKey(dayId), "near", runId],
    queryFn: async ({ signal }) => {
      const params = { path: { day_id: dayId, run_id: runId } };
      const { data } = await api.GET("/api/v1/days/{day_id}/runs/{run_id}/lifts", { params, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
  });

/** The whole pistes near a run, the best match first. */
export const nearbyPistesQuery = (dayId: number, runId: number) =>
  queryOptions({
    queryKey: [...ridesKey(dayId), "pistes", runId],
    queryFn: async ({ signal }) => {
      const params = { path: { day_id: dayId, run_id: runId } };
      const { data } = await api.GET("/api/v1/days/{day_id}/runs/{run_id}/pistes", { params, signal });
      if (!data) throw new Error("Empty response");
      return data;
    },
  });

function answered<T>(data: T | undefined): T {
  if (!data) throw new Error("Empty response");
  return data;
}

export async function addRide(dayId: number, body: AddRide) {
  const params = { path: { day_id: dayId } };
  return answered((await api.POST("/api/v1/days/{day_id}/rides/lifts", { params, body })).data);
}

export async function changeRide(dayId: number, rideId: number, body: ChangeRide) {
  const params = { path: { day_id: dayId, ride_id: rideId } };
  return answered((await api.PATCH("/api/v1/days/{day_id}/rides/lifts/{ride_id}", { params, body })).data);
}

export async function removeRide(dayId: number, rideId: number, revision: string) {
  const params = { path: { day_id: dayId, ride_id: rideId }, query: { revision } };
  return answered((await api.DELETE("/api/v1/days/{day_id}/rides/lifts/{ride_id}", { params })).data);
}

export async function addPiste(dayId: number, body: AddPiste) {
  const params = { path: { day_id: dayId } };
  return answered((await api.POST("/api/v1/days/{day_id}/rides/pistes", { params, body })).data);
}

export async function swapPiste(dayId: number, runId: number, pisteId: number, body: SwapPiste) {
  const params = { path: { day_id: dayId, run_id: runId, piste_id: pisteId } };
  return answered((await api.PUT("/api/v1/days/{day_id}/runs/{run_id}/pistes/{piste_id}", { params, body })).data);
}

export async function removePiste(dayId: number, runId: number, pisteId: number, revision: string) {
  const params = { path: { day_id: dayId, run_id: runId, piste_id: pisteId }, query: { revision } };
  return answered((await api.DELETE("/api/v1/days/{day_id}/runs/{run_id}/pistes/{piste_id}", { params })).data);
}
