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

/** What a DELETE answers, and how often one was sent. */
let removal: () => Response | Promise<Response>;
let removals = 0;

/** `write` answers a change; by default the server takes it. */
function show(data: Strava, write: () => Response | Promise<Response> = () => new Response(null, { status: 204 }), page = <StravaPage />) {
  sent = [];
  removals = 0;
  vi.stubGlobal("fetch", async (request: Request) => {
    if (request.method === "GET") return Response.json(removals > 0 ? { ...data, connected: false } : data);
    if (request.method === "DELETE") {
      const answer = await removal();
      if (answer.ok) removals += 1;
      return answer;
    }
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

const privately = () => screen.findByRole("switch", { name: t("strava.private") });

test("private activities on: asks the server for those alone, then goes to Strava", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => undefined);
  show(strava());
  expect((await privately()).getAttribute("aria-checked")).toBe("false");
  // What comes with it is said before the tap
  expect(screen.getByText(t("strava.privateHint"))).toBeDefined();
  fireEvent.click(await privately());
  await vi.waitFor(() => expect(assign).toHaveBeenCalledWith(CONNECT));
  expect(sent).toEqual([{ may_read_private: true }]);
  expect(await checked()).toBe("false");
});

test("private activities off: at once, says what stays and leads to Strava", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => undefined);
  show(strava({ may_write: true, may_read_private: true }));
  expect(screen.queryByText(t("strava.privateOff"))).toBeNull();
  fireEvent.click(await privately());
  await screen.findByText(t("strava.privateOff"));
  expect((await privately()).getAttribute("aria-checked")).toBe("false");
  expect(sent).toEqual([{ may_read_private: false }]);
  expect(await checked()).toBe("true");
  expect(screen.getByRole("link", { name: t("strava.connectAgain") }).getAttribute("href")).toBe(CONNECT);
  expect(screen.getByText(t("strava.privateGo"), { exact: false })).toBeDefined();
  expect(assign).not.toHaveBeenCalled();
});

test("says that Strava did not allow private activities, until they are switched off", async () => {
  show(strava({ missing: ["private"] }));
  await screen.findByText(t("strava.missingPrivate"));
  expect(screen.queryByText(t("strava.missingWrite"))).toBeNull();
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

const press = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const open = async () => fireEvent.click(await screen.findByRole("button", { name: t("strava.disconnect") }));

test("disconnecting is asked twice, with the safe answer focused", async () => {
  removal = () => Response.json({ revoked: true });
  show(strava());
  await open();
  expect(document.activeElement?.textContent).toBe(t("strava.keep"));
  expect(screen.getByText(t("strava.disconnectText"))).toBeDefined();
  press(t("strava.keep"));
  expect(screen.queryByText(t("strava.disconnectText"))).toBeNull();
  expect(document.activeElement?.textContent).toBe(t("strava.disconnect"));
  expect(removals).toBe(0);
});

test.each([
  [true, "strava.gone"],
  [false, "strava.notRevoked"],
  [null, "strava.alreadyGone"],
] as const)("says what came of it: revoked %s", async (revoked, key) => {
  removal = () => Response.json({ revoked });
  show(strava());
  await open();
  press(t("strava.disconnectYes"));
  await vi.waitFor(() => expect(document.activeElement?.textContent).toBe(t(key)));
  expect(screen.getByText(t("strava.off"))).toBeDefined();
  expect(removals).toBe(1);
});

test("a busy link says to try again, and stays", async () => {
  removal = () => Response.json({ error: { code: "busy", message: "", fields: [] } }, { status: 503 });
  show(strava());
  await open();
  press(t("strava.disconnectYes"));
  await vi.waitFor(() => expect(screen.getByRole("alert").textContent).toBe(t("strava.busy")));
  expect(screen.getByRole("button", { name: t("strava.disconnectYes") })).toBeDefined();
  expect(screen.queryByText(t("strava.off"))).toBeNull();
});

test("without a confirmed address there is no button, only the way to confirm one", async () => {
  show(strava({ can_sign_in: false }));
  expect((await screen.findByRole("link", { name: t("strava.confirmFirst") })).getAttribute("href")).toBe("/accounts/email/");
  expect(screen.queryByRole("button", { name: t("strava.disconnect") })).toBeNull();
  expect(screen.queryByText(t("strava.thenEmail"))).toBeNull();
});

test("without a password it says how to sign in afterwards", async () => {
  show(strava({ has_password: false }));
  await screen.findByText(t("strava.thenEmail"));
  expect(screen.getByRole("link", { name: t("strava.setPassword") }).getAttribute("href")).toBe("/accounts/password/set/");
  expect(screen.getByRole("button", { name: t("strava.disconnect") })).toBeDefined();
});
