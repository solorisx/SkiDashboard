import { queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api, ApiError } from "./client";

export type Imports = components["schemas"]["ImportsOut"];
export type ImportRow = components["schemas"]["ImportRow"];
export type Sent = components["schemas"]["SentOut"];
export type Reason = NonNullable<ImportRow["reason"]>;

/** Told of a 401 before the client leaves for sign-in. */
export const session = { ended: () => {} };

/** `fetch` that lets `heard` see the response before the client acts on it. */
const watched = (heard?: (response: Response) => void) => async (request: Request) => {
  const response = await globalThis.fetch(request);
  if (response.status === 401) session.ended();
  heard?.(response);
  return response;
};

/** The id of the user who is signed in now. */
export async function signedInAs() {
  const { data } = await api.GET("/api/v1/me", { fetch: watched() });
  return data?.id;
}

/** Every answer of the list carries the number of its request, so that it can be told what it may know of. */
let asked = 0;
export const lastAsked = () => asked;

export const importsQuery = queryOptions({
  queryKey: ["imports"],
  queryFn: async ({ signal }) => {
    const number = ++asked;
    const { data } = await api.GET("/api/v1/imports", { signal, fetch: watched() });
    if (!data) throw new Error("Empty response");
    return { ...data, asked: number };
  },
  staleTime: 0,
  refetchOnWindowFocus: "always",
});

/**
 * Sends one file. `form` holds it as `file`. `answered` hears the status and, on a 429, the seconds of `Retry-After`.
 */
export async function sendFile(form: FormData, signal: AbortSignal, answered: (status: number, retryAfter: number) => void) {
  const { data } = await api.POST("/api/v1/imports/files", {
    // The body is the form; the generated type speaks of its field
    body: { file: "" },
    bodySerializer: () => form,
    signal,
    fetch: watched((response) => answered(response.status, Number(response.headers.get("Retry-After")) || 0)),
  });
  if (!data) throw new Error("Empty response");
  return data;
}

/** A file that is gone already counts as removed. */
export async function removeFile(id: number) {
  try {
    await api.DELETE("/api/v1/imports/{upload_id}", { params: { path: { upload_id: id } } });
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 404)) throw error;
  }
}
