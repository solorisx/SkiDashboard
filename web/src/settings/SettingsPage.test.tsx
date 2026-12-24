import { type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { createQueryClient } from "../app/queryClient";
import type { Settings } from "../api/settings";
import { t } from "../messages/settings";
import { SettingsPage } from "./SettingsPage";

const STORED: Settings = {
  time_zone: "Europe/Zurich",
  time_zones: ["America/Argentina/Salta", "Europe/London", "Europe/Zurich", "UTC"],
  season_start: { month: 7, day: 1 },
  excluded_lift_types: ["magic_carpet", "funicular"],
  lift_types: ["chair_lift", "magic_carpet", "zip_tow"],
  summary_email: false,
  newsletter: true,
  theme: "light",
};

let sent: object[] = [];
let client: QueryClient;

const refused = (status: number, path: string[]) =>
  Response.json({ error: { code: "x", message: "x", fields: [{ path, code: "x" }] } }, { status });
const merged = (body: object) => Response.json({ ...STORED, ...body });

/** `write` answers a change; by default the server takes it. */
async function show(write: (body: object) => Response | Promise<Response> = merged, stored: Settings = STORED) {
  sent = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    if (request.method === "GET") return Response.json(stored);
    const body = (await request.json()) as object;
    sent.push(body);
    return write(body);
  });
  client = createQueryClient();
  for (const key of ["me", "days", "areas", "passes"]) client.setQueryData([key], {});
  render(
    <QueryClientProvider client={client}>
      <SettingsPage />
    </QueryClientProvider>,
  );
  await screen.findByRole("heading", { level: 2, name: t("settings.season") });
}

afterEach(cleanup);

const card = (title: string) => within(screen.getByRole("region", { name: title }));
const dates = () => card(t("settings.season"));
const lifts = () => card(t("settings.lifts"));
const select = (name: string) => screen.getByLabelText(name) as HTMLSelectElement;
const choose = (name: string, value: string) => fireEvent.change(select(name), { target: { value } });
const box = (name: string) => screen.getByRole("checkbox", { name }) as HTMLInputElement;
const save = (of: ReturnType<typeof card>) => of.getByRole("button", { name: t("settings.save") });
const counted = () => ({
  me: client.getQueryState(["me"])?.isInvalidated,
  others: ["days", "areas", "passes"].filter((key) => client.getQueryData([key]) !== undefined),
});

test("shows what is stored, the zones by region and the time there", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.setSystemTime(new Date("2026-12-24T13:05:00Z"));
  await show();
  expect([select(t("settings.day")).value, select(t("settings.month")).value]).toEqual(["1", "7"]);
  expect(select(t("settings.zone")).value).toBe("Europe/Zurich");
  expect([...document.querySelectorAll("optgroup")].map((group) => group.label)).toEqual(["America", "Europe"]);
  expect(screen.getByRole("option", { name: "Argentina/Salta" })).toBeDefined();
  expect(dates().getByText(/^Now it is 24 Dec 2026, 14:05$/)).toBeDefined();
  choose(t("settings.zone"), "Europe/London");
  expect(dates().getByText(/^Now it is 24 Dec 2026, 13:05$/)).toBeDefined();
  vi.useRealTimers();
});

test("a zone that this browser doesn't know has no time", async () => {
  await show(merged, { ...STORED, time_zone: "Mars/Olympus", time_zones: ["Mars/Olympus"] });
  expect(screen.queryByText(/^Now it is/)).toBeNull();
});

test("Save is active only after a change, and sends only what changed", async () => {
  await show();
  expect(save(dates()).getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(save(dates()));
  choose(t("settings.month"), "9");
  choose(t("settings.month"), "7");
  expect(save(dates()).getAttribute("aria-disabled")).toBe("true");
  expect(sent).toEqual([]);

  choose(t("settings.month"), "9");
  expect(save(dates()).getAttribute("aria-disabled")).toBeNull();
  fireEvent.click(save(dates()));
  expect(await dates().findByText(t("settings.saved"))).toBeDefined();
  expect(sent).toEqual([{ season_start: { month: 9, day: 1 } }]);
  expect(save(dates()).getAttribute("aria-disabled")).toBe("true");
  expect(counted()).toEqual({ me: true, others: [] });

  choose(t("settings.zone"), "UTC");
  expect(dates().queryByText(t("settings.saved"))).toBeNull();
  fireEvent.click(save(dates()));
  await dates().findByText(t("settings.saved"));
  expect(sent[1]).toEqual({ time_zone: "UTC" });
});

test.each([
  ["a day of no year", () => refused(422, ["body", "season_start"]), t("settings.noSuchDay")],
  ["a server error", () => new Response(null, { status: 500 }), t("settings.failed")],
  ["no connection", () => Promise.reject(new TypeError("Failed to fetch")), t("settings.offline")],
])("a refused save keeps the input and says why: %s", async (_name, write, reason) => {
  await show(write);
  choose(t("settings.day"), "31");
  choose(t("settings.month"), "4");
  fireEvent.click(save(dates()));
  expect(await dates().findByText(reason)).toBeDefined();
  expect([select(t("settings.day")).value, select(t("settings.month")).value]).toEqual(["31", "4"]);
  expect(save(dates()).getAttribute("aria-disabled")).toBeNull();
  expect(dates().queryByText(t("settings.saved"))).toBeNull();
  expect(counted()).toEqual({ me: false, others: ["days", "areas", "passes"] });
});

test("the reason stands at the field the server names", async () => {
  await show(() => refused(422, ["body", "time_zone"]));
  choose(t("settings.zone"), "UTC");
  fireEvent.click(save(dates()));
  await dates().findByText(t("settings.unknownZone"));
  const zone = select(t("settings.zone"));
  expect(zone.getAttribute("aria-invalid")).toBe("true");
  expect(document.getElementById(zone.getAttribute("aria-describedby")!)?.textContent).toBe(t("settings.unknownZone"));
});

test("a ticked lift type counts; the stored types that aren't offered are sent back", async () => {
  await show();
  expect([box("Chairlifts").checked, box("Magic carpets").checked, box("Zip tow").checked]).toEqual([true, false, true]);
  expect(save(lifts()).getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(box("Chairlifts"));
  fireEvent.click(box("Magic carpets"));
  fireEvent.click(save(lifts()));
  await lifts().findByText(t("settings.saved"));
  expect(sent).toEqual([{ excluded_lift_types: ["funicular", "chair_lift"] }]);
  expect(counted()).toEqual({ me: true, others: [] });
});

test("without lift types there is no card for them", async () => {
  await show(merged, { ...STORED, lift_types: [] });
  expect(screen.queryByRole("region", { name: t("settings.lifts") })).toBeNull();
});

test("a mail is saved on tap, and nothing is counted again", async () => {
  await show();
  fireEvent.click(box(t("settings.summary")));
  await vi.waitFor(() => expect(sent).toEqual([{ summary_email: true }]));
  expect(box(t("settings.summary")).checked).toBe(true);
  expect(box(t("settings.newsletter")).checked).toBe(true);
  expect(counted()).toEqual({ me: false, others: ["days", "areas", "passes"] });
});

test("a mail switch that fails goes back and says why", async () => {
  let answer: (response: Response) => void;
  await show(() => new Promise((resolve) => (answer = resolve)));
  fireEvent.click(box(t("settings.newsletter")));
  // The new state while it is on its way, and no second tap on it
  await vi.waitFor(() => expect(box(t("settings.newsletter")).checked).toBe(false));
  fireEvent.click(box(t("settings.newsletter")));
  await vi.waitFor(() => expect(sent).toHaveLength(1));
  answer!(refused(422, ["body", "newsletter"]));
  expect(await screen.findByText(t("settings.failed"))).toBeDefined();
  expect(box(t("settings.newsletter")).checked).toBe(true);
  expect(sent).toEqual([{ newsletter: false }]);
});

test("two answers on the way don't undo each other", async () => {
  const waiting: (() => void)[] = [];
  // Each answer is the settings as they were before the other change
  await show((body) => new Promise((resolve) => waiting.push(() => resolve(merged(body)))));
  fireEvent.click(box(t("settings.summary")));
  fireEvent.click(box(t("settings.newsletter")));
  await vi.waitFor(() => expect(waiting).toHaveLength(2));
  waiting[1]!();
  waiting[0]!();
  await vi.waitFor(() => expect(box(t("settings.summary")).getAttribute("aria-busy")).toBeNull());
  expect([box(t("settings.summary")).checked, box(t("settings.newsletter")).checked]).toEqual([true, false]);
});

test("leads to the rest of the settings in the current app", async () => {
  await show();
  expect(screen.getByRole("link", { name: t("settings.moreLink") }).getAttribute("href")).toBe("/accounts/profile/");
});
