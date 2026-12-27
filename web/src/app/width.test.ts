import { afterEach, beforeEach, expect, test, vi } from "vitest";

import index from "../../index.html?raw";
import { healWidth, lastWidth, page } from "./width";

const PIXEL = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 Chrome/142.0.0.0 Mobile Safari/537.36";
const IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148";
const VIEWPORT = /<meta name="viewport" content="([^"]*)"/.exec(index)![1]!;
const HEALING = "width=412, initial-scale=1, viewport-fit=cover";

/** What heals the page that the test stands for. */
type Fault = "none" | "tag" | "reload";

let device: { agent: string; coarse: boolean; screen: number };
let layout: number;
let reload: ReturnType<typeof vi.spyOn>;
let tag: HTMLMetaElement;
let set: string[];

beforeEach(() => {
  vi.useFakeTimers();
  device = { agent: PIXEL, coarse: true, screen: 412 };
  layout = 412;
  set = [];
  vi.spyOn(navigator, "userAgent", "get").mockImplementation(() => device.agent);
  vi.spyOn(window.screen, "width", "get").mockImplementation(() => device.screen);
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(pointer: coarse)" && device.coarse }));
  Object.defineProperty(document.documentElement, "clientWidth", { configurable: true, get: () => layout });
  tag = document.head.appendChild(Object.assign(document.createElement("meta"), { name: "viewport" }));
  tag.content = VIEWPORT;
  reload = vi.spyOn(page, "reload").mockImplementation(() => {});
});

afterEach(() => {
  vi.useRealTimers();
  tag.remove();
  delete (document.documentElement as { clientWidth?: number }).clientWidth;
  localStorage.clear();
  sessionStorage.clear();
});

/** The page takes a new width, healed or not by the tag as `fault` says. */
function widen(fault: Fault) {
  layout = fault === "none" ? 412 : 980;
  let content = VIEWPORT;
  Object.defineProperty(tag, "content", {
    configurable: true,
    get: () => content,
    set: (value: string) => {
      set.push((content = value));
      if (fault === "tag" && value === HEALING) layout = 412;
    },
  });
}

/** A load of the page in this tab, to its end. */
async function load(fault: Fault, later?: Fault) {
  widen(fault);
  void healWidth();
  await vi.advanceTimersByTimeAsync(500);
  if (later) widen(later);
  await vi.advanceTimersByTimeAsync(5000);
}

test("too wide and the tag heals it: no reload, and the tag ends as in index.html", async () => {
  await load("tag");
  expect(set).toEqual([HEALING, VIEWPORT]);
  expect(reload).not.toHaveBeenCalled();
  expect(lastWidth()).toMatchObject({ step: "tag", layout: 980, screen: 412 });
});

test.each([
  [980, "tag"],
  [900, "tag"],
  [899, undefined],
])("on 412, laid out %i px wide: %s", async (width, step) => {
  widen("tag");
  layout = width;
  void healWidth();
  await vi.advanceTimersByTimeAsync(5000);
  expect(lastWidth()?.step).toBe(step);
});

test("still wide: one reload, and wide again after it none", async () => {
  await load("reload");
  expect(reload).toHaveBeenCalledOnce();
  await load("reload");
  await load("reload");
  expect(reload).toHaveBeenCalledOnce();
  expect(lastWidth()).toMatchObject({ step: "none", layout: 980, screen: 412 });
  expect(tag.content).toBe(VIEWPORT);
});

test("healed by the reload; a later return in the same tab is healed again", async () => {
  await load("reload");
  await load("none");
  expect(lastWidth()).toMatchObject({ step: "reload", layout: 412 });
  await load("reload");
  expect(reload).toHaveBeenCalledTimes(2);
});

test("the reload, then the tag", async () => {
  await load("reload");
  await load("tag");
  expect(lastWidth()?.step).toBe("both");
  expect(reload).toHaveBeenCalledOnce();
});

test("wide only at the second look, each time: one reload", async () => {
  await load("none", "reload");
  await load("none", "reload");
  await load("none", "reload");
  expect(reload).toHaveBeenCalledOnce();
  expect(lastWidth()?.step).toBe("none");
});

test("a reload of the user's own after a failed one is not counted as ours", async () => {
  await load("reload");
  await load("reload");
  await load("none");
  expect(lastWidth()?.step).toBe("none");
});

test.each(["getItem", "setItem"] as const)("storage refuses %s: the tag only, no error", async (method) => {
  vi.spyOn(Storage.prototype, method).mockImplementation(() => {
    throw new DOMException("refused", "SecurityError");
  });
  await load("reload");
  expect(set).toContain(HEALING);
  expect(reload).not.toHaveBeenCalled();
});

test.each(["pointerdown", "keydown", "input"])("after %s: no reload", async (type) => {
  widen("reload");
  void healWidth();
  document.body.dispatchEvent(new Event(type, { bubbles: true }));
  await vi.advanceTimersByTimeAsync(5000);
  expect(reload).not.toHaveBeenCalled();
  expect(lastWidth()?.step).toBe("none");
});

test("a touch between the looks: no reload either", async () => {
  widen("none");
  void healWidth();
  await vi.advanceTimersByTimeAsync(500);
  window.dispatchEvent(new Event("pointerdown"));
  widen("reload");
  await vi.advanceTimersByTimeAsync(5000);
  expect(reload).not.toHaveBeenCalled();
});

test("a hidden page: no reload", async () => {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  await load("reload");
  expect(reload).not.toHaveBeenCalled();
});

test("more than 3 s since the start: no reload", async () => {
  vi.stubGlobal("requestAnimationFrame", (done: () => void) => setTimeout(done, 1100));
  await load("reload");
  await vi.advanceTimersByTimeAsync(5000);
  expect(reload).not.toHaveBeenCalled();
  expect(lastWidth()?.step).toBe("none");
});

test.each([
  ["a phone at its width", { layout: 412 }],
  ["a phone held sideways, 915 on 915", { layout: 915, screen: 915 }],
  ["a phone held sideways, 980 on 915", { layout: 980, screen: 915 }],
  ["split screen", { layout: 412, screen: 915 }],
  ["a tablet", { layout: 800, screen: 800 }],
  ["a page zoomed out to 75 %, 549 on 412", { layout: 549 }],
  ["an iPhone held sideways", { layout: 844, screen: 390, agent: IPHONE }],
  ["an agent without Android, as with Desktop site", { layout: 980, agent: PIXEL.replace("Android 10", "X11") }],
  ["a mouse", { layout: 980, coarse: false }],
])("nothing for %s", async (_, { layout: width, ...other }) => {
  Object.assign(device, other);
  layout = width;
  void healWidth();
  await vi.advanceTimersByTimeAsync(5000);
  expect(tag.content).toBe(VIEWPORT);
  expect(reload).not.toHaveBeenCalled();
  expect(lastWidth()).toBeNull();
});

test("nothing for content that is too wide", async () => {
  vi.stubGlobal("innerWidth", 980);
  await load("none");
  expect(set).toEqual([]);
  expect(lastWidth()).toBeNull();
});
