import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { navigation } from "../api/client";
import type { Strava } from "../api/strava";
import { createQueryClient } from "../app/queryClient";
import { strava } from "../import/fixtures";
import { t } from "../messages/settings";
import { StravaPage, StravaRow } from "./StravaPage";

const CONNECT = "/accounts/strava/login/?process=connect&next=/app/settings/strava";

let sent: object[] = [];

/** `write` answers a change; by default the server takes it. */
function show(data: Strava, write: () => Response | Promise<Response> = () => new Response(null, { status: 204 }), page = <StravaPage />) {
  sent = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    if (request.method === "GET") return Response.json(data);
    sent.push((await request.json()) as object);
    return write();
  });
  render(
    <MemoryRouter>
      <QueryClientProvider client={createQueryClient()}>{page}</QueryClientProvider>
    </MemoryRouter>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const toggle = () => screen.findByRole("switch", { name: t("strava.write") });
const checked = async () => (await toggle()).getAttribute("aria-checked");

test("on: asks the server, then goes to Strava", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => undefined);
  show(strava());
  expect(await checked()).toBe("false");
  fireEvent.click(await toggle());
  fireEvent.click(await toggle());
  await vi.waitFor(() => expect(assign).toHaveBeenCalledWith(CONNECT));
  expect(sent).toEqual([{ may_write: true }]);
  expect(await checked()).toBe("true");
  expect(screen.queryByText(t("strava.writeOff"))).toBeNull();
});

test("off: at once, and says what stays", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => undefined);
  show(strava({ may_write: true }));
  fireEvent.click(await toggle());
  await screen.findByText(t("strava.writeOff"));
  expect(await checked()).toBe("false");
  expect(sent).toEqual([{ may_write: false }]);
  expect(assign).not.toHaveBeenCalled();
});

test("a failed change leaves the switch as it was", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => undefined);
  show(strava(), () => Promise.reject(new TypeError("Failed to fetch")));
  fireEvent.click(await toggle());
  expect((await screen.findByRole("alert")).textContent).toBe(t("settings.offline"));
  expect(await checked()).toBe("false");
  expect(assign).not.toHaveBeenCalled();
});

test("says what Strava did not grant", async () => {
  show(strava({ missing: ["read", "write"] }));
  await screen.findByText(t("strava.missingRead"));
  expect(screen.getByText(t("strava.missingWrite"))).toBeDefined();
  expect(screen.getByRole("link", { name: t("strava.button") }).getAttribute("href")).toBe(CONNECT);
});

test("says nothing when all is granted", async () => {
  show(strava());
  await toggle();
  expect(screen.queryByText(t("strava.missingRead"))).toBeNull();
  expect(screen.queryByText(t("strava.missingWrite"))).toBeNull();
  expect(screen.queryByRole("link", { name: t("strava.button") })).toBeNull();
});

test("not connected: no switch, a way to the import screen", async () => {
  show(strava({ connected: false }));
  expect((await screen.findByRole("link", { name: t("strava.connectThere") })).getAttribute("href")).toBe("/import");
  expect(screen.queryByRole("switch")).toBeNull();
});

test.each([
  [true, "strava.on"],
  [false, "strava.off"],
] as const)("the row in the settings, connected %s", async (connected, key) => {
  show(strava({ connected }), undefined, <StravaRow />);
  await screen.findByText(t(key));
  expect(screen.getByRole("link").getAttribute("href")).toBe("/settings/strava");
});
