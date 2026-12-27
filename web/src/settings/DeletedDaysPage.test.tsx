import { onlineManager, type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/settings";
import { DeletedDaysPage } from "./DeletedDaysPage";
import { SettingsPage } from "./SettingsPage";

const days = (count: number, total = count) => ({
  connected: true,
  total,
  items: Array.from({ length: count }, (_, i) => ({
    id: i + 1,
    provider: "strava",
    start: null as string | null,
    strava_url: `https://www.strava.com/activities/${100 + i}`,
    deleted_on: `2026-01-${String(14 - i).padStart(2, "0")}T12:00:00Z`,
  })),
});

const settings = {
  language: "en",
  languages: ["en"],
  time_zone: "Europe/Zurich",
  time_zones: ["Europe/Zurich"],
  season_start: { month: 7, day: 1 },
  excluded_lift_types: [],
  lift_types: [],
  summary_email: false,
  newsletter: false,
  theme: "light",
};

let client: QueryClient;
let sent: string[];

const answer = (status: number, code = "x", headers?: Record<string, string>) =>
  Response.json({ error: { code, message: "x", fields: [] } }, { status, ...(headers && { headers }) });
const restored = (result: string) => async () => Response.json({ result });

function show(
  list: object = days(2),
  write: () => Promise<Response> = restored("importing"),
  page = <DeletedDaysPage />,
  at = "/settings/deleted-days",
  polar = "off",
) {
  sent = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (request.method === "POST") {
      sent.push(pathname);
      return write();
    }
    if (pathname.endsWith("/deleted-days")) return Response.json(list);
    return new Promise<Response>(() => {});
  });
  client = createQueryClient();
  client.setQueryData(["me"], { time_zone: "Europe/Zurich", polar });
  for (const key of ["days", "areas", "passes"]) client.setQueryData([key], {});
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[at]}>{page}</MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  onlineManager.setOnline(true);
});

const rows = () => screen.findAllByRole("listitem");
const button = (row: HTMLElement) => within(row).getByRole("button");
const said = (row: HTMLElement) => within(row).getByRole("status").textContent;
const kept = () => ["days", "areas", "passes"].filter((key) => client.getQueryData([key]) !== undefined);

test("lists each day with its date, its page at Strava and a button that names it", async () => {
  show(days(2, 14));
  const [first, second] = await rows();
  expect(screen.getByRole("heading", { level: 1, name: t("deleted.title") })).toBeDefined();
  expect(within(first!).getByText("Deleted on 14 Jan 2026")).toBeDefined();
  expect(button(second!).getAttribute("aria-label")).toBe("Restore, deleted on 13 Jan 2026");
  const out = within(first!).getByRole("link", { name: t("deleted.strava") });
  expect([out.getAttribute("href"), out.getAttribute("target"), out.getAttribute("rel")]).toEqual([
    "https://www.strava.com/activities/100",
    "_blank",
    "noopener noreferrer",
  ]);
  expect(screen.getByText("12 older ones aren't shown.")).toBeDefined();
  expect(screen.getByRole("link", { name: t("more.settings") }).getAttribute("href")).toBe("/settings");
});

test("says the day itself where it is known, and links only a day from Strava", async () => {
  const row = { deleted_on: "2026-01-14T12:00:00Z", start: null, strava_url: null };
  show({
    connected: true,
    total: 4,
    items: [
      { ...row, id: 1, provider: "strava", start: "2026-01-10T09:00:00Z", strava_url: "https://www.strava.com/activities/1" },
      { ...row, id: 2, provider: "file", start: "2026-01-08T09:00:00Z" },
      { ...row, id: 3, provider: "polar", start: "2026-01-06T09:00:00Z" },
      { ...row, id: 4, provider: "file" },
    ],
  });
  const shown = (await rows()).map((item) => ({
    lines: [...item.querySelectorAll("p")].map((line) => line.textContent),
    links: within(item)
      .queryAllByRole("link")
      .map((out) => out.getAttribute("href")),
  }));
  expect(shown).toEqual([
    { lines: ["Day of 10 Jan 2026", "Deleted on 14 Jan 2026"], links: ["https://www.strava.com/activities/1"] },
    { lines: ["Day of 8 Jan 2026", "Deleted on 14 Jan 2026", "From a file"], links: [] },
    { lines: ["Day of 6 Jan 2026", "Deleted on 14 Jan 2026", "From Polar"], links: [] },
    { lines: ["Deleted on 14 Jan 2026", "From a file"], links: [] },
  ]);
});

const oneOfEach = {
  connected: true,
  total: 3,
  items: ["polar", "file", "strava"].map((provider, i) => ({
    id: i + 1,
    provider,
    start: "2026-01-10T09:00:00Z",
    strava_url: provider === "strava" ? "https://www.strava.com/activities/1" : null,
    deleted_on: "2026-01-14T12:00:00Z",
  })),
};

test.each([
  ["connected", "Free again. It comes back within a few hours, if Polar still has it.", null],
  ["available", "Free again. Connect Polar to bring it back.", "/settings/polar"],
  ["off", "Free again.", null],
])("a freed day from Polar, with Polar %s: what brings it back, and never the file import", async (polar, text, way) => {
  show(oneOfEach, restored("unblocked"), undefined, undefined, polar);
  const [row, file] = await rows();
  fireEvent.click(button(row!));
  await vi.waitFor(() => expect(said(row!)).toBe(text));
  const links = within(row!).queryAllByRole("link");
  expect(links.map((out) => [out.getAttribute("href"), out.textContent])).toEqual(way ? [[way, t("deleted.connectPolar")]] : []);
  // The other sources keep their words
  fireEvent.click(button(file!));
  await vi.waitFor(() => expect(said(file!)).toBe(t("deleted.unblocked")));
  expect(within(file!).getByRole("link", { name: t("deleted.import") })).toBeDefined();
});

test("each button is described by its day, also where two were deleted on one date", async () => {
  const [first, second] = oneOfEach.items;
  const bare = { ...first!, id: 3, start: null };
  show({ connected: true, total: 3, items: [first, { ...second!, start: "2026-01-08T09:00:00Z" }, bare] });
  const described = (await rows()).map((row) => document.getElementById(button(row).getAttribute("aria-describedby") ?? "")?.textContent ?? null);
  expect(described).toEqual(["Day of 10 Jan 2026", "Day of 8 Jan 2026", null]);
});

test("says when there are none", async () => {
  show(days(0));
  expect(await screen.findByText(t("deleted.none"))).toBeDefined();
});

test("a restored day keeps its row and the focus, is sent once, and the days are fetched anew", async () => {
  show();
  const [row, other] = await rows();
  button(row!).focus();
  fireEvent.click(button(row!));
  fireEvent.click(button(row!));
  await vi.waitFor(() => expect(said(row!)).toBe(t("deleted.importing")));
  expect(document.activeElement).toBe(button(row!));
  expect(button(row!).getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(button(row!));
  expect(sent).toEqual(["/api/v1/deleted-days/1/restore"]);
  expect(kept()).toEqual([]);
  // Back in the tab the list isn't read again
  window.dispatchEvent(new Event("visibilitychange"));
  expect(await rows()).toHaveLength(2);
  expect([said(other!), button(other!).getAttribute("aria-disabled")]).toEqual(["", null]);
  expect(within(row!).queryByRole("link", { name: t("deleted.import") })).toBeNull();
});

test("without a connection the day is free again, with a way to the import", async () => {
  show(days(1), restored("unblocked"));
  const [row] = await rows();
  fireEvent.click(button(row!));
  await vi.waitFor(() => expect(said(row!)).toBe(t("deleted.unblocked")));
  expect(within(row!).getByRole("link", { name: t("deleted.import") }).getAttribute("href")).toBe("/import");
});

test.each([
  ["an import running", answer(409, "import_running"), t("deleted.running"), true],
  ["too soon", answer(429, "rate_limited", { "Retry-After": "300" }), "You can try again at 08:05.", true],
  ["too soon without a time", answer(429), t("deleted.againLater"), true],
  ["gone", answer(404), t("deleted.gone"), true],
  ["a server error", answer(500), t("deleted.failed"), false],
] as const)("%s: said in the row, which can be tried again", async (_name, response, text, refused) => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.setSystemTime(new Date("2026-01-20T13:00:00Z"));
  // The setting says Zurich; the time is told in the device's zone
  vi.stubEnv("TZ", "America/New_York");
  show(days(2), async () => response.clone());
  const [row, other] = await rows();
  fireEvent.click(button(row!));
  await vi.waitFor(() => expect(said(row!)).toBe(text));
  expect(said(other!)).toBe("");
  expect(button(row!).getAttribute("aria-disabled")).toBeNull();
  expect(kept()).toEqual(refused ? ["days", "areas", "passes"] : []);
  fireEvent.click(button(row!));
  await vi.waitFor(() => expect(sent).toHaveLength(2));
  vi.useRealTimers();
  vi.unstubAllEnvs();
});

test("no answer: it isn't known, so the days are fetched anew", async () => {
  show(days(1), () => Promise.reject(new TypeError("Failed to fetch")));
  onlineManager.setOnline(false);
  const [row] = await rows();
  fireEvent.click(button(row!));
  await vi.waitFor(() => expect(said(row!)).toBe(t("deleted.unknown")));
  expect(kept()).toEqual([]);
});

test.each([
  [3, "Deleted days (3)"],
  [0, null],
])("the settings lead to them only when there are some: %s", async (total, name) => {
  show(days(0, total), undefined, <SettingsPage />);
  client.setQueryData(["settings"], settings);
  await screen.findByRole("heading", { level: 2, name: t("settings.account") });
  await vi.waitFor(() => expect(client.getQueryData(["deleted-days-count"])).toBeDefined());
  // Also drawn, where there is something to draw
  await act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
  await vi.waitFor(() =>
    expect(screen.queryByRole("link", { name: /Deleted days/ })?.getAttribute("href") ?? null).toBe(name && "/settings/deleted-days"),
  );
  expect(screen.queryByRole("link", { name: /Deleted days/ })?.textContent ?? null).toBe(name);
});

test("after a restore neither the settings nor the list, seen again, has that day", async () => {
  let left = days(2);
  show(
    {},
    async () => {
      left = days(1);
      return Response.json({ result: "importing" });
    },
    <Routes>
      <Route path="/" element={<SettingsPage />} />
      <Route path="/settings" element={<SettingsPage />} />
      <Route path="/settings/deleted-days" element={<DeletedDaysPage />} />
    </Routes>,
    "/",
  );
  const serve = window.fetch;
  vi.stubGlobal("fetch", async (request: Request) =>
    request.method === "GET" && request.url.endsWith("/deleted-days") ? Response.json(left) : serve(request),
  );
  client.setQueryData(["settings"], settings);
  fireEvent.click(await screen.findByRole("link", { name: "Deleted days (2)" }));
  const [row] = await rows();
  fireEvent.click(button(row!));
  await vi.waitFor(() => expect(said(row!)).toBe(t("deleted.importing")));
  fireEvent.click(screen.getByRole("link", { name: t("more.settings") }));
  fireEvent.click(await screen.findByRole("link", { name: "Deleted days (1)" }));
  await vi.waitFor(async () => expect(await rows()).toHaveLength(1));
});
