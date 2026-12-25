import { afterEach, beforeEach, expect, test, vi } from "vitest";

const load = async () => {
  vi.resetModules();
  return import("./worker");
};
const fetch = vi.fn<(url: string) => Promise<Response>>();
const create = vi.fn<(blob: Blob) => string>();
const revoke = vi.fn<(url: string) => void>();
const control = (controller: unknown) => Object.defineProperty(navigator, "serviceWorker", { configurable: true, value: { controller } });

beforeEach(() => {
  let count = 0;
  create.mockReset().mockImplementation(() => `blob:${++count}`);
  revoke.mockReset();
  fetch.mockReset().mockImplementation(async () => new Response("worker"));
  vi.stubGlobal("fetch", fetch);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: create, revokeObjectURL: revoke }));
});
afterEach(() => {
  Reflect.deleteProperty(navigator, "serviceWorker");
  vi.unstubAllGlobals();
});

test("with the app's worker: from a blob address, one for all maps, freed with the last, fetched once", async () => {
  control({});
  const worker = await load();
  await worker.loadWorker();
  expect([worker.takeAddress(), worker.takeAddress()]).toEqual(["blob:1", "blob:1"]);
  worker.freeAddress();
  expect(revoke).not.toHaveBeenCalled();
  worker.freeAddress();
  expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:1");
  await worker.loadWorker();
  expect(worker.takeAddress()).toBe("blob:2");
  expect(fetch).toHaveBeenCalledOnce();
});

test.each<[string, unknown, () => Promise<Response>]>([
  ["without the app's worker", null, async () => new Response("worker")],
  ["when it can't be fetched", {}, () => Promise.reject(new TypeError("Failed to fetch"))],
  ["when it is gone", {}, async () => new Response("", { status: 404 })],
])("%s: the file's own address", async (_, controller, answer) => {
  control(controller);
  fetch.mockImplementation(answer);
  const worker = await load();
  await worker.loadWorker();
  expect(worker.takeAddress()).toMatch(/maplibre-gl-worker/);
  worker.freeAddress();
  expect(create).not.toHaveBeenCalled();
  expect(revoke).not.toHaveBeenCalled();
});
