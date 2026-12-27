import { onlineManager, type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { fakeDevice } from "../app/fakeDevice";
import { createQueryClient } from "../app/queryClient";
import type { Settings } from "../api/settings";
import { navigation } from "../app/worker";
import { t } from "../messages/settings";
import { SettingsPage } from "./SettingsPage";

const STORED: Settings = {
  language: "en",
  languages: ["en"],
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
/** What a GET answers. */
let read: () => Response | Promise<Response>;

const refused = (status: number, path: string[]) =>
  Response.json({ error: { code: "x", message: "x", fields: [{ path, code: "x" }] } }, { status });
const merged = (body: object) => Response.json({ ...STORED, ...body });

/** `write` answers a change; by default the server takes it. */
async function show(write: (body: object) => Response | Promise<Response> = merged, stored: Settings = STORED) {
  sent = [];
  read = () => Response.json(stored);
  vi.stubGlobal("fetch", async (request: Request) => {
    // Who is signed in is never read again here, so that what a change invalidates stays marked
    if (request.url.endsWith("/api/v1/me")) return new Promise<Response>(() => {});
    if (request.method === "GET") return read();
    const body = (await request.json()) as object;
    sent.push(body);
    return write(body);
  });
  client = createQueryClient();
  for (const key of ["days", "rides", "areas", "passes"]) client.setQueryData([key], {});
  client.setQueryData(["me"], { theme: stored.theme });
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <SettingsPage />
      </QueryClientProvider>
    </MemoryRouter>,
  );
  await screen.findByRole("heading", { level: 2, name: t("settings.season") });
}

afterEach(() => {
  cleanup();
  localStorage.clear();
  onlineManager.setOnline(true);
});

const lost = () => Promise.reject(new TypeError("Failed to fetch"));
const again = () => void client.refetchQueries({ queryKey: ["settings"] });
/** An answer that is given when the test says so. */
function held(response: () => Response) {
  let give!: () => void;
  const answer = new Promise<Response>((resolve) => (give = () => resolve(response())));
  return { answer: () => answer, give };
}

const card = (title: string) => within(screen.getByRole("region", { name: title }));
const dates = () => card(t("settings.season"));
const lifts = () => card(t("settings.lifts"));
const select = (name: string) => screen.getByLabelText(name) as HTMLSelectElement;
const choose = (name: string, value: string) => fireEvent.change(select(name), { target: { value } });
const box = (name: string) => screen.getByRole("checkbox", { name }) as HTMLInputElement;
const save = (of: ReturnType<typeof card>) => of.getByRole("button", { name: t("settings.save") });
const counted = () => ({
  me: client.getQueryState(["me"])?.isInvalidated,
  others: ["days", "rides", "areas", "passes"].filter((key) => client.getQueryData([key]) !== undefined),
});

const appearance = () => card(t("settings.appearance"));
const themes = () =>
  appearance()
    .getAllByRole("radio")
    .map((radio) => [radio.closest("label")!.textContent, (radio as HTMLInputElement).checked]);
const pick = (name: string) => fireEvent.click(appearance().getByRole("radio", { name }));

test("the appearance comes first: three choices in a named group, saved on tap, the drawn samples silent", async () => {
  fakeDevice(true);
  await show();
  expect(screen.getAllByRole("region")[0]).toBe(screen.getByRole("region", { name: t("settings.appearance") }));
  expect(appearance().getByRole("group", { name: t("settings.appearance") })).toBeDefined();
  expect(themes()).toEqual([
    [t("settings.light"), true],
    [t("settings.dark"), false],
    [t("settings.device"), false],
  ]);
  expect(new Set(appearance().getAllByRole("radio").map((radio) => (radio as HTMLInputElement).name)).size).toBe(1);
  expect(appearance().queryByRole("button")).toBeNull();
  expect(appearance().queryByRole("img")).toBeNull();
  pick(t("settings.device"));
  await vi.waitFor(() => expect(sent).toEqual([{ theme: "dark" }]));
  expect(localStorage.getItem("slopelog-theme-device")).not.toBeNull();
  expect(themes()[2]).toEqual([t("settings.device"), true]);
  pick(t("settings.light"));
  await vi.waitFor(() => expect(sent).toEqual([{ theme: "dark" }, { theme: "light" }]));
  expect(localStorage.getItem("slopelog-theme-device")).toBeNull();
  expect(themes()[0]).toEqual([t("settings.light"), true]);
});

test("a theme that can't be saved stays chosen, says so and can be tried again", async () => {
  await show(lost);
  pick(t("settings.dark"));
  await vi.waitFor(() => expect(appearance().getByRole("alert").textContent).toBe(t("settings.themeFailed")));
  expect(themes()[1]).toEqual([t("settings.dark"), true]);
  fireEvent.click(appearance().getByRole("button", { name: t("app.retry") }));
  await vi.waitFor(() => expect(sent).toEqual([{ theme: "dark" }, { theme: "dark" }]));
});

test("without storage the device isn't offered", async () => {
  fakeDevice(true);
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("no storage");
  });
  await show();
  expect(themes().map(([name]) => name)).toEqual([t("settings.light"), t("settings.dark")]);
  vi.restoreAllMocks();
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
  // Each option's value is the month it names
  expect(dates().getByRole<HTMLOptionElement>("option", { name: "July" }).value).toBe("7");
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
  ["no answer", lost, t("settings.offline")],
  ["a refusal without a field", () => new Response(null, { status: 403 }), t("settings.refused")],
])("a refused save keeps the input and says why: %s", async (_name, write, reason) => {
  await show(write);
  choose(t("settings.day"), "31");
  choose(t("settings.month"), "4");
  fireEvent.click(save(dates()));
  expect(await dates().findByText(reason)).toBeDefined();
  expect([select(t("settings.day")).value, select(t("settings.month")).value]).toEqual(["31", "4"]);
  expect(save(dates()).getAttribute("aria-disabled")).toBeNull();
  expect(dates().queryByText(t("settings.saved"))).toBeNull();
  expect(counted()).toEqual({ me: false, others: ["days", "rides", "areas", "passes"] });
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
  expect(counted()).toEqual({ me: false, others: ["days", "rides", "areas", "passes"] });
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
  expect(await screen.findByText(t("settings.refused"))).toBeDefined();
  expect(box(t("settings.newsletter")).checked).toBe(true);
  expect(sent).toEqual([{ newsletter: false }]);
});

test("a second change waits for the first, so that no answer overtakes a later one", async () => {
  const first = held(() => merged({ summary_email: true }));
  await show((body) => ("summary_email" in body ? first.answer() : merged(body)));
  fireEvent.click(box(t("settings.summary")));
  fireEvent.click(box(t("settings.newsletter")));
  await vi.waitFor(() => expect(sent).toHaveLength(1));
  expect(box(t("settings.newsletter")).checked).toBe(false);
  first.give();
  await vi.waitFor(() => expect(sent).toHaveLength(2));
  await vi.waitFor(() => expect(box(t("settings.newsletter")).getAttribute("aria-busy")).toBeNull());
  expect([box(t("settings.summary")).checked, box(t("settings.newsletter")).checked]).toEqual([true, false]);
});

test.each(["before", "during"])("a read begun %s a save never overwrites it", async (when) => {
  const write = held(() => merged({ summary_email: true }));
  const old = held(() => Response.json(STORED));
  await show(write.answer);
  read = old.answer;
  if (when === "before") again();
  fireEvent.click(box(t("settings.summary")));
  await vi.waitFor(() => expect(sent).toHaveLength(1));
  if (when === "during") again();
  write.give();
  await vi.waitFor(() => expect(box(t("settings.summary")).getAttribute("aria-busy")).toBeNull());
  old.give();
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(box(t("settings.summary")).checked).toBe(true);
});

test.each([
  ["lost", lost],
  ["a server error", () => new Response(null, { status: 502 })],
])("an answer that is %s after the change was stored: Saved, and counted again", async (_name, write) => {
  await show(write);
  read = () => Response.json({ ...STORED, season_start: { month: 9, day: 1 } });
  choose(t("settings.month"), "9");
  fireEvent.click(save(dates()));
  expect(await dates().findByText(t("settings.saved"))).toBeDefined();
  expect(save(dates()).getAttribute("aria-disabled")).toBe("true");
  expect(counted()).toEqual({ me: true, others: [] });
});

test("lost lift types count as stored by the offered ones alone", async () => {
  await show(lost);
  read = () => Response.json({ ...STORED, excluded_lift_types: ["magic_carpet", "chair_lift", "funicular"] });
  fireEvent.click(box("Chairlifts"));
  fireEvent.click(save(lifts()));
  expect(await lifts().findByText(t("settings.saved"))).toBeDefined();
});

test("nothing can be read: it isn't known, the input stays, the rest is counted again, and Try again settles it", async () => {
  let online = false;
  await show((body) => (online ? merged(body) : lost()));
  read = lost;
  choose(t("settings.month"), "9");
  fireEvent.click(save(dates()));
  expect(await dates().findByText(t("settings.unknown"))).toBeDefined();
  expect(select(t("settings.month")).value).toBe("9");
  expect(counted()).toEqual({ me: true, others: [] });
  online = true;
  fireEvent.click(dates().getByRole("button", { name: t("app.retry") }));
  expect(await dates().findByText(t("settings.saved"))).toBeDefined();
  expect(dates().queryByText(t("settings.unknown"))).toBeNull();
  expect(sent).toHaveLength(2);
});

test("a mail that may be stored keeps the tap, and a later read settles it", async () => {
  await show(lost);
  read = lost;
  fireEvent.click(box(t("settings.summary")));
  expect(await screen.findByText(t("settings.unknown"))).toBeDefined();
  expect(box(t("settings.summary")).checked).toBe(true);
  expect(screen.getByRole("button", { name: t("app.retry") })).toBeDefined();
  // Another card's save is no read of this one
  read = () => Response.json(STORED);
  await new Promise((resolve) => setTimeout(resolve, 5));
  await client.refetchQueries({ queryKey: ["settings"] });
  await vi.waitFor(() => expect(screen.queryByText(t("settings.unknown"))).toBeNull());
  expect(box(t("settings.summary")).checked).toBe(false);
});

test("another card's save doesn't settle what isn't known", async () => {
  await show((body) => ("summary_email" in body ? lost() : merged(body)));
  read = lost;
  fireEvent.click(box(t("settings.summary")));
  await screen.findByText(t("settings.unknown"));
  await new Promise((resolve) => setTimeout(resolve, 5));
  fireEvent.click(box(t("settings.newsletter")));
  await vi.waitFor(() => expect(box(t("settings.newsletter")).getAttribute("aria-busy")).toBeNull());
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(screen.getByText(t("settings.unknown"))).toBeDefined();
});

test("a second click on Save before the page shows the first sends nothing", async () => {
  const write = held(() => merged({ season_start: { month: 9, day: 1 } }));
  await show(write.answer);
  choose(t("settings.month"), "9");
  fireEvent.click(save(dates()));
  fireEvent.click(save(dates()));
  write.give();
  await dates().findByText(t("settings.saved"));
  expect(sent).toHaveLength(1);
});

test("without a connection a save fails at once", async () => {
  await show(lost);
  read = lost;
  onlineManager.setOnline(false);
  choose(t("settings.month"), "9");
  fireEvent.click(save(dates()));
  expect(await dates().findByText(t("settings.unknown"))).toBeDefined();
});

test("what is changed while a save is on its way stays", async () => {
  const write = held(() => merged({ season_start: { month: 9, day: 1 } }));
  await show(write.answer);
  choose(t("settings.month"), "9");
  fireEvent.click(save(dates()));
  await vi.waitFor(() => expect(sent).toHaveLength(1));
  choose(t("settings.month"), "10");
  write.give();
  await vi.waitFor(() => expect(save(dates()).textContent).toBe(t("settings.save")));
  await vi.waitFor(() => expect(client.getQueryData<Settings>(["settings"])!.season_start.month).toBe(9));
  expect(select(t("settings.month")).value).toBe("10");
  expect(save(dates()).getAttribute("aria-disabled")).toBeNull();
});

test("leads to the account pages, deletion last", async () => {
  await show();
  expect(card(t("settings.account")).getAllByRole("link").map((a) => [a.textContent, a.getAttribute("href")])).toEqual([
    [t("settings.email"), "/accounts/email/"],
    [t("settings.password"), "/accounts/password/change/"],
    [t("settings.export"), "/accounts/export/"],
    [t("settings.delete"), "/accounts/delete/"],
  ]);
});

const SEVERAL: Settings = { ...STORED, languages: ["en", "de", "fr"] };
const languages = () => card(t("settings.language"));
const language = () => languages().getByRole<HTMLSelectElement>("combobox");
const choice = (value: string) => fireEvent.change(language(), { target: { value } });
const speak = (value: string) => {
  choice(value);
  fireEvent.click(save(languages()));
};
const reloads = () => vi.spyOn(navigation, "reload").mockImplementation(() => {});
/** Long enough for a reload that would come too early. */
const settle = () => new Promise((resolve) => setTimeout(resolve, 150));

test("with one language there is no card for it", async () => {
  await show();
  expect(screen.queryByRole("region", { name: t("settings.language") })).toBeNull();
  expect(screen.queryByLabelText(t("settings.language"))).toBeNull();
});

test("the language comes first, each by its own name and marked as that language", async () => {
  await show(merged, { ...SEVERAL, language: "de" });
  expect(screen.getAllByRole("region")[0]).toBe(screen.getByRole("region", { name: t("settings.language") }));
  expect([...language().options].map((option) => [option.value, option.lang, option.textContent])).toEqual([
    ["en", "en", "English"],
    ["de", "de", "Deutsch"],
    ["fr", "fr", "Français"],
  ]);
  expect(language().value).toBe("de");
});

test("a choice alone saves nothing, also by keyboard, and Save is active only while it differs", async () => {
  await show(merged, SEVERAL);
  const reload = reloads();
  expect(save(languages()).getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(save(languages()));
  // An arrow key on the closed select changes its value
  for (const value of ["de", "fr"]) {
    fireEvent.keyDown(language(), { key: "ArrowDown" });
    choice(value);
  }
  expect(save(languages()).getAttribute("aria-disabled")).toBeNull();
  choice("en");
  expect(save(languages()).getAttribute("aria-disabled")).toBe("true");
  await settle();
  expect(sent).toEqual([]);
  expect(reload).not.toHaveBeenCalled();
});

test("a saved language: written once by a double tap, and only then the page loads again", async () => {
  const write = held(() => merged({ language: "de" }));
  await show(write.answer, SEVERAL);
  const reload = reloads();
  speak("de");
  fireEvent.click(save(languages()));
  await vi.waitFor(() => expect(sent).toEqual([{ language: "de" }]));
  await settle();
  expect(reload).not.toHaveBeenCalled();
  expect(language().value).toBe("de");
  write.give();
  await vi.waitFor(() => expect(reload).toHaveBeenCalledOnce());
  await settle();
  expect(sent).toHaveLength(1);
  expect(language().value).toBe("de");
  expect(counted()).toEqual({ me: false, others: ["days", "rides", "areas", "passes"] });
});

test("a reload that didn't come, as the user stayed, doesn't stop the next one", async () => {
  await show(merged, SEVERAL);
  const reload = reloads();
  speak("de");
  await vi.waitFor(() => expect(reload).toHaveBeenCalledOnce());
  speak("fr");
  await vi.waitFor(() => expect(reload).toHaveBeenCalledTimes(2));
  expect(sent).toEqual([{ language: "de" }, { language: "fr" }]);
});

test("a stored language is followed by the reload also with the screen left", async () => {
  const write = held(() => merged({ language: "de" }));
  await show(write.answer, SEVERAL);
  const reload = reloads();
  speak("de");
  await vi.waitFor(() => expect(sent).toHaveLength(1));
  cleanup();
  write.give();
  await vi.waitFor(() => expect(reload).toHaveBeenCalledOnce());
});

test.each([
  ["no longer offered", () => refused(422, ["body", "language"]), t("settings.refused")],
  ["a server error", () => new Response(null, { status: 500 }), t("settings.failed")],
  ["no answer", lost, t("settings.offline")],
])("a language that isn't saved goes back and says why: %s", async (_name, write, reason) => {
  await show(write, SEVERAL);
  const reload = reloads();
  speak("fr");
  await vi.waitFor(() => expect(languages().getByRole("alert").textContent).toBe(reason));
  await settle();
  expect(language().value).toBe("en");
  expect(save(languages()).getAttribute("aria-disabled")).toBe("true");
  expect(reload).not.toHaveBeenCalled();
  // A new choice takes the reason away
  choice("de");
  expect(languages().getByRole("alert").textContent).toBe("");
});

test("without a signal the language goes back", async () => {
  await show(lost, SEVERAL);
  read = lost;
  onlineManager.setOnline(false);
  const reload = reloads();
  speak("de");
  expect(await screen.findByText(t("settings.unknown"))).toBeDefined();
  expect(language().value).toBe("en");
  expect(languages().queryByRole("button", { name: t("app.retry") })).toBeNull();
  expect(reload).not.toHaveBeenCalled();
});

test.each([
  ["stored too", () => merged({ language: "fr" }), "fr"],
  ["refused", () => refused(422, ["body", "language"]), "de"],
])("one language stored, a second one %s while the reload waits: one reload", async (_name, second, shown) => {
  const mail = held(() => merged({ newsletter: false }));
  const first = held(() => merged({ language: "de" }));
  await show((body) => {
    if ("newsletter" in body) return mail.answer();
    return (body as Settings).language === "de" ? first.answer() : second();
  }, SEVERAL);
  const reload = reloads();
  speak("de");
  // Another save in between
  fireEvent.click(box(t("settings.newsletter")));
  first.give();
  await vi.waitFor(() => expect(client.getQueryData<Settings>(["settings"])!.language).toBe("de"));
  await vi.waitFor(() => expect(save(languages()).textContent).toBe(t("settings.save")));
  speak("fr");
  await settle();
  expect(reload).not.toHaveBeenCalled();
  mail.give();
  await vi.waitFor(() => expect(sent).toEqual([{ language: "de" }, { newsletter: false }, { language: "fr" }]));
  await vi.waitFor(() => expect(reload).toHaveBeenCalled());
  await settle();
  expect(reload).toHaveBeenCalledOnce();
  expect(language().value).toBe(shown);
});

test("the reload waits for a theme that is still being saved", async () => {
  const theme = held(() => merged({ theme: "dark" }));
  await show((body) => ("theme" in body ? theme.answer() : merged(body)), SEVERAL);
  const reload = reloads();
  pick(t("settings.dark"));
  speak("de");
  await vi.waitFor(() => expect(sent).toHaveLength(2));
  await settle();
  expect(reload).not.toHaveBeenCalled();
  theme.give();
  await vi.waitFor(() => expect(reload).toHaveBeenCalledOnce());
});

test("two columns in the order of the phone: how it looks first, then mails to the account", async () => {
  await show();
  expect(screen.getByRole("main").classList.contains("side:@container")).toBe(true);
  const grid = screen.getByRole("region", { name: t("settings.appearance") }).parentElement!.parentElement!;
  expect(grid.classList.contains("@min-[56rem]:grid")).toBe(true);
  const titles = [...grid.children].map((column) => [...column.querySelectorAll("h2")].map((h2) => h2.textContent));
  expect(titles[0]).toEqual([t("settings.appearance"), t("settings.season"), t("settings.lifts")]);
  expect(titles[1]![0]).toBe(t("settings.mails"));
  expect(titles[1]!.at(-1)).toBe(t("settings.account"));
});
