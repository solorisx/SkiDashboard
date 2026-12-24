import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { t } from "../messages/install";

const PHONE = "Mozilla/5.0 (Linux; Android 15)";
const INSIDE_AN_APP = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148";
const IPHONE = `${INSIDE_AN_APP} Safari/604.1`;
const DAY = 24 * 3_600_000;

type Device = { phone?: boolean; standalone?: boolean; userAgent?: string };

function device({ phone = true, standalone = false, userAgent = PHONE }: Device = {}) {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("standalone") ? standalone : phone }));
  vi.spyOn(navigator, "userAgent", "get").mockReturnValue(userAgent);
}

/** A new start of the app: the module keeps what one page load knows. */
async function start() {
  cleanup();
  vi.resetModules();
  const install = await import("./prompt");
  install.startInstall();
  return install;
}

/** Chrome's offer, with the answer the user gives. */
function offer(outcome: "accepted" | "dismissed" = "dismissed") {
  const prompt = vi.fn<() => Promise<void>>(async () => {});
  const event = Object.assign(new Event("beforeinstallprompt", { cancelable: true }), { prompt, userChoice: Promise.resolve({ outcome }) });
  act(() => void window.dispatchEvent(event));
  return { event, prompt };
}

const card = () => screen.queryByRole("heading", { name: t("install.title") });
const button = (name: "install.button" | "install.how" | "install.close" | "install.row") => screen.getByRole("button", { name: t(name) });

/** The card of the Days page as drawn on a start, after the part has had time to arrive. */
async function days(make: () => void = () => {}) {
  const install = await start();
  make();
  await vi.dynamicImportSettled();
  render(
    <main>
      <h1 tabIndex={-1}>{t("install.title") && t("install.row")}</h1>
      <install.InstallCard />
    </main>,
  );
  return install;
}

/** The first use, then the next day. */
async function secondDay() {
  await start();
  vi.advanceTimersByTime(DAY);
}

beforeEach(() => {
  localStorage.clear();
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(2026, 0, 10, 12));
  device();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

test("signed out here without a signal: a start writes nothing back onto the cleared device", async () => {
  document.cookie = "csrftoken=one";
  localStorage.setItem("slopelog-signing-out", "one");
  await start();
  expect(Object.keys(localStorage)).toEqual(["slopelog-signing-out"]);
  document.cookie = "csrftoken=; max-age=0";
});

test("no card on the first day, one on the second", async () => {
  await days(offer);
  expect(card()).toBeNull();
  vi.advanceTimersByTime(DAY);
  await days(offer);
  expect(card()).not.toBeNull();
});

test("the offer is kept for the tap, and nothing asks before it", async () => {
  await secondDay();
  let made!: ReturnType<typeof offer>;
  await days(() => (made = offer()));
  expect(made.event.defaultPrevented).toBe(true);
  expect(made.prompt).not.toHaveBeenCalled();
  fireEvent.click(button("install.button"));
  expect(made.prompt).toHaveBeenCalledOnce();
  expect(card()).toBeNull();
  expect(document.activeElement?.tagName).toBe("H1");
});

test("closed: never again", async () => {
  await secondDay();
  await days(offer);
  fireEvent.click(button("install.close"));
  expect(card()).toBeNull();
  expect(localStorage.getItem("slopelog-install")).toBe("over");
  await days(offer);
  expect(card()).toBeNull();
});

test("shown on three days, then never again", async () => {
  await secondDay();
  for (const day of [1, 2]) {
    // A second look on the same day counts once
    for (const look of [1, 2]) {
      await days(offer);
      expect([day, look, card() !== null]).toEqual([day, look, true]);
    }
    vi.advanceTimersByTime(DAY);
  }
  await days(offer);
  expect(card()).not.toBeNull();
  expect(localStorage.getItem("slopelog-install")).toBe("over");
  vi.advanceTimersByTime(DAY);
  await days(offer);
  expect(card()).toBeNull();
});

test.each([
  ["installed", { standalone: true }],
  ["a computer", { phone: false }],
])("no card on %s", async (_, change) => {
  await secondDay();
  device(change);
  await days(offer);
  expect(card()).toBeNull();
});

test("no card without an offer, and none that comes after the list is drawn", async () => {
  await secondDay();
  await days();
  offer();
  await act(() => vi.dynamicImportSettled());
  expect(card()).toBeNull();
});

test("an iPhone has the steps instead of a question", async () => {
  device({ userAgent: IPHONE });
  await secondDay();
  await days();
  expect(screen.queryByRole("button", { name: t("install.button") })).toBeNull();
  expect(screen.queryByText(t("install.share"))).toBeNull();
  fireEvent.click(button("install.how"));
  for (const step of ["install.share", "install.add", "install.open"] as const) expect(screen.getByText(t(step))).toBeDefined();
});

test("inside another app on an iPhone: no card and no row, as the steps can't be followed there", async () => {
  device({ userAgent: INSIDE_AN_APP });
  await secondDay();
  await days();
  expect(card()).toBeNull();
  await more();
  expect(row()).toBeNull();
});

test("a question the browser won't ask: the row names its menu", async () => {
  let made!: ReturnType<typeof offer>;
  await more(() => (made = offer()));
  made.prompt.mockRejectedValue(new Error("no gesture"));
  await act(async () => void fireEvent.click(button("install.row")));
  fireEvent.click(button("install.row"));
  expect(screen.getByText(t("install.menu"))).toBeDefined();
});

test("an iPhone with the app on its home screen", async () => {
  device({ userAgent: IPHONE });
  vi.stubGlobal("navigator", { userAgent: IPHONE, standalone: true });
  expect((await start()).way()).toBeNull();
});

test.each(["getItem", "setItem"] as const)("storage that fails at %s: no card and no error", async (method) => {
  await secondDay();
  if (method === "setItem") localStorage.clear();
  vi.spyOn(Storage.prototype, method).mockImplementation(() => {
    throw new Error("private");
  });
  await days(offer);
  vi.advanceTimersByTime(DAY);
  await days(offer);
  expect(card()).toBeNull();
});

async function more(make: () => void = () => {}) {
  const install = await start();
  render(
    <ul>
      <install.InstallEntry />
    </ul>,
  );
  make();
  await act(() => vi.dynamicImportSettled());
  return install;
}

const row = () => screen.queryByRole("button", { name: t("install.row") });

test("the row is there while installing is possible, on any day and size", async () => {
  device({ phone: false });
  await more();
  expect(row()).toBeNull();
  await more(offer);
  expect(row()).not.toBeNull();
});

test("refused: the row stays and says where to find it; accepted: it goes", async () => {
  let made!: ReturnType<typeof offer>;
  await more(() => (made = offer()));
  await act(async () => void fireEvent.click(button("install.row")));
  expect(made.prompt).toHaveBeenCalledOnce();
  fireEvent.click(button("install.row"));
  expect(screen.getByText(t("install.menu"))).toBeDefined();
  expect(made.prompt).toHaveBeenCalledOnce();

  offer("accepted");
  await act(async () => void fireEvent.click(button("install.row")));
  expect(row()).toBeNull();
});

test("installed from the browser's menu: the row goes", async () => {
  await more(offer);
  act(() => void window.dispatchEvent(new Event("appinstalled")));
  expect(row()).toBeNull();
});

test("the browser's bar follows the theme", async () => {
  const meta = document.head.appendChild(Object.assign(document.createElement("meta"), { name: "theme-color", content: "" }));
  const style = document.head.appendChild(document.createElement("style"));
  style.textContent = ":root { --sl-bg-page: light } :root.dark { --sl-bg-page: dark }";
  await start();
  expect(meta.content).toBe("light");
  document.documentElement.classList.add("dark");
  await vi.waitFor(() => expect(meta.content).toBe("dark"));
  document.documentElement.classList.remove("dark");
  meta.remove();
  style.remove();
});
