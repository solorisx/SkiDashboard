import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { fakeDevice } from "./fakeDevice";

const ENTRY = "/static/app/assets/index-a1.js";

class FakeWorker extends EventTarget {
  state: ServiceWorkerState;
  /** What it answers; undefined as the worker that removes itself, which has no listener. */
  mine: boolean | undefined;
  postMessage = vi.fn<(data: unknown, ports?: MessagePort[]) => void>((_data, ports) => {
    if (this.mine !== undefined) ports?.[0]?.postMessage({ mine: this.mine });
  });
  constructor(state: ServiceWorkerState, mine?: boolean) {
    super();
    this.state = state;
    this.mine = mine;
  }
  become(state: ServiceWorkerState) {
    this.state = state;
    this.dispatchEvent(new Event("statechange"));
  }
}

class FakeRegistration extends EventTarget {
  installing: FakeWorker | null = null;
  waiting: FakeWorker | null = null;
  update = vi.fn<() => Promise<void>>(async () => {});
}

let registration: FakeRegistration;
let register: ReturnType<typeof vi.fn<() => Promise<FakeRegistration | undefined>>>;
let module: typeof import("./worker");

const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

async function start(production = true) {
  module.startWorker(production);
  await settle();
}

beforeEach(async () => {
  vi.resetModules();
  module = await import("./worker");
  registration = new FakeRegistration();
  register = vi.fn<() => Promise<FakeRegistration | undefined>>(async () => registration);
  Object.defineProperty(navigator, "serviceWorker", { configurable: true, value: { register } });
  vi.spyOn(module.navigation, "reload").mockImplementation(() => {});
  document.head.innerHTML = `<script type="module" src="${ENTRY}"></script>`;
});

afterEach(() => {
  vi.useRealTimers();
  Reflect.deleteProperty(navigator, "serviceWorker");
  localStorage.clear();
  document.documentElement.classList.remove("dark");
});

test("registers the worker of /app/ in a production build only", async () => {
  await start(false);
  expect(register).not.toHaveBeenCalled();
  await start();
  expect(register).toHaveBeenCalledWith("/app/sw.js", { scope: "/app/" });
});

test("in another language the worker has an address of its own", async () => {
  vi.resetModules();
  vi.doMock("../messages/language", () => ({ LANGUAGE: "de" }));
  module = await import("./worker");
  vi.doUnmock("../messages/language");
  await start();
  expect(register).toHaveBeenCalledWith("/app/sw.js?lang=de", { scope: "/app/" });
});

test("waits for the page to have loaded", async () => {
  vi.spyOn(document, "readyState", "get").mockReturnValue("interactive");
  await start();
  expect(register).not.toHaveBeenCalled();
  window.dispatchEvent(new Event("load"));
  expect(register).toHaveBeenCalled();
});

test("copes without workers, with an empty answer and with a refusal", async () => {
  register.mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error("refused"));
  await start();
  await start();
  Reflect.deleteProperty(navigator, "serviceWorker");
  await start();
  expect(register).toHaveBeenCalledTimes(2);
});

test("a waiting worker of another build is offered, one of the same build is not", async () => {
  registration.waiting = new FakeWorker("installed", true);
  await start();
  expect(registration.waiting.postMessage).toHaveBeenCalledWith({ entry: ENTRY }, expect.anything());
  expect(module.newVersion.shown()).toBe(false);

  const other = new FakeWorker("installing", false);
  registration.installing = other;
  registration.dispatchEvent(new Event("updatefound"));
  await settle();
  expect(other.postMessage).not.toHaveBeenCalled();
  other.become("installed");
  await settle();
  expect(module.newVersion.shown()).toBe(true);
});

test("a failed install and the worker that removes itself offer nothing", async () => {
  const failed = new FakeWorker("installing", false);
  registration.installing = failed;
  await start();
  failed.become("redundant");
  const off = new FakeWorker("installed");
  registration.installing = off;
  registration.dispatchEvent(new Event("updatefound"));
  await settle();
  expect(failed.postMessage).not.toHaveBeenCalled();
  expect(module.newVersion.shown()).toBe(false);
});

test("closed, it stays away until the next start, also for a newer one", async () => {
  registration.waiting = new FakeWorker("installed", false);
  await start();
  module.newVersion.close();
  registration.installing = new FakeWorker("installed", false);
  registration.dispatchEvent(new Event("updatefound"));
  await settle();
  expect(module.newVersion.shown()).toBe(false);
});

test("reloads on the tap once the new worker is active, and only then", async () => {
  const worker = new FakeWorker("installed", false);
  registration.waiting = worker;
  await start();
  // Another tab let it take over: this page stays as it is
  worker.become("activated");
  expect(module.navigation.reload).not.toHaveBeenCalled();
  worker.state = "installed";
  module.newVersion.reload();
  expect(worker.postMessage).toHaveBeenLastCalledWith({ type: "activate" });
  worker.become("activating");
  expect(module.navigation.reload).not.toHaveBeenCalled();
  worker.become("activated");
  expect(module.navigation.reload).toHaveBeenCalledTimes(1);
});

test("after another tab let it take over, the tap reloads at once", async () => {
  const worker = new FakeWorker("installed", false);
  registration.waiting = worker;
  await start();
  worker.become("activated");
  module.newVersion.reload();
  expect(module.navigation.reload).toHaveBeenCalledTimes(1);
});

test("a worker that doesn't take over still gets the reload", async () => {
  registration.waiting = new FakeWorker("installed", false);
  await start();
  vi.useFakeTimers();
  module.newVersion.reload();
  vi.advanceTimersByTime(4000);
  expect(module.navigation.reload).toHaveBeenCalledTimes(1);
});

test("one tap reloads once, also if the worker takes over late", async () => {
  const worker = new FakeWorker("installed", false);
  registration.waiting = worker;
  await start();
  vi.useFakeTimers();
  module.newVersion.reload();
  vi.advanceTimersByTime(4000);
  worker.become("activated");
  expect(module.navigation.reload).toHaveBeenCalledTimes(1);
});

test("asks for an update when the app is shown again, at most once an hour", async () => {
  await start();
  const shown = (after: number) => {
    vi.spyOn(Date, "now").mockReturnValue(now + after);
    document.dispatchEvent(new Event("visibilitychange"));
  };
  const now = Date.now();
  shown(60_000);
  expect(registration.update).not.toHaveBeenCalled();
  shown(3_700_000);
  shown(3_800_000);
  expect(registration.update).toHaveBeenCalledTimes(1);
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  shown(8_000_000);
  expect(registration.update).toHaveBeenCalledTimes(1);
});

test("only the built-in page gets the stored theme: the server's page keeps its own", () => {
  module.rememberTheme("dark");
  module.applyStoredTheme();
  expect(document.documentElement.classList.contains("dark")).toBe(false);
  document.documentElement.dataset.stored = "";
  localStorage.clear();
  module.applyStoredTheme();
  expect(document.documentElement.classList.contains("dark")).toBe(false);
  module.rememberTheme("dark");
  module.applyStoredTheme();
  expect(document.documentElement.classList.contains("dark")).toBe(true);
  delete document.documentElement.dataset.stored;
});

test("on a marked device the built-in page takes the device's theme, not the stored one", () => {
  fakeDevice(true);
  document.documentElement.dataset.stored = "";
  module.rememberTheme("light");
  localStorage.setItem("slopelog-theme-device", "1");
  module.applyStoredTheme();
  expect(document.documentElement.classList.contains("dark")).toBe(true);
  document.documentElement.classList.remove("dark");
  fakeDevice(false);
  module.rememberTheme("dark");
  module.applyStoredTheme();
  expect(document.documentElement.classList.contains("dark")).toBe(false);
  delete document.documentElement.dataset.stored;
  localStorage.clear();
});
