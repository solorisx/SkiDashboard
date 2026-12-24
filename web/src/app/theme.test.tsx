import { type QueryClient, QueryClientProvider, useQueryClient } from "@tanstack/react-query";
import { act, cleanup, render } from "@testing-library/react";
import { type ReactNode, useEffect, useSyncExternalStore } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { fakeDevice } from "./fakeDevice";
import { createQueryClient } from "./queryClient";
import { canFollow, chooseTheme, notSaved, onSent, tell } from "./sendTheme";
import { followedTheme, useTheme } from "./theme";

const MARK = "slopelog-theme-device";

let client: QueryClient;
let sent: unknown[];
let write: () => Promise<Response>;
let device: ReturnType<typeof fakeDevice>;

const refuse = () => {
  throw new Error("no storage");
};
const taken = async () => Response.json({ theme: "light" });
const lost = () => Promise.reject(new TypeError("Failed to fetch"));
const meTheme = () => client.getQueryData<{ theme: string }>(["me"])?.theme;

beforeEach(() => {
  client = createQueryClient();
  sent = [];
  write = taken;
  device = fakeDevice(false);
  vi.stubGlobal("fetch", async (request: Request) => {
    if (request.method === "GET") return Response.json({ id: 1, theme: "light" });
    sent.push(await request.json());
    return write();
  });
  // The answers of /me are this user's: nothing on the device is another's
  localStorage.setItem("slopelog-owner", "1");
  client.setQueryData(["me"], { id: 1, theme: "light" });
});
afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.restoreAllMocks();
});

function Reader() {
  const cache = useQueryClient();
  const failed = useSyncExternalStore(onSent, () => notSaved(cache));
  return <p data-failed={failed}>{useTheme()}</p>;
}
/** As App does it. */
function Sender() {
  const cache = useQueryClient();
  const theme = useTheme();
  useEffect(() => {
    if (theme && followedTheme()) tell(cache);
  }, [theme, cache]);
  return null;
}
const draw = (children: ReactNode) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
/** The app's one sender beside two readers, as the screen and a map. */
const app = (
  <>
    <Sender />
    <Reader />
    <Reader />
  </>
);
const reader = () => document.querySelector("p")!;
const seen = () => reader().textContent;
const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));

test("without the mark the account's theme counts, whatever the device shows", async () => {
  device.set(true);
  render(draw(app));
  await settle();
  expect(seen()).toBe("light");
  act(() => device.set(false));
  act(() => device.set(true));
  await settle();
  expect(seen()).toBe("light");
  expect(sent).toEqual([]);
});

test("with the mark the device's theme counts live, and each switch is sent once", async () => {
  localStorage.setItem(MARK, "1");
  const { rerender } = render(draw(app));
  await settle();
  expect(sent).toEqual([]);
  act(() => device.set(true));
  expect(seen()).toBe("dark");
  await settle();
  rerender(draw(app));
  await settle();
  expect(sent).toEqual([{ theme: "dark" }]);
  expect(meTheme()).toBe("dark");
  act(() => device.set(false));
  await settle();
  expect(sent).toEqual([{ theme: "dark" }, { theme: "light" }]);
});

test("at a start with the mark and another theme on the account the device's is sent", async () => {
  localStorage.setItem(MARK, "1");
  device.set(true);
  client.removeQueries();
  render(draw(app));
  await settle();
  await settle();
  expect(sent).toEqual([{ theme: "dark" }]);
  expect(seen()).toBe("dark");
});

test("a change on the account doesn't start the devices taking turns", async () => {
  localStorage.setItem(MARK, "1");
  render(draw(app));
  await settle();
  act(() => void client.setQueryData(["me"], { id: 1, theme: "dark" }));
  await settle();
  expect(sent).toEqual([]);
  expect(seen()).toBe("light");
});

test("light or dark removes the mark, is shown at once and stored; the device follows with what it shows", async () => {
  render(draw(app));
  act(() => chooseTheme(client, "device"));
  expect(localStorage.getItem(MARK)).not.toBeNull();
  await settle();
  act(() => chooseTheme(client, "dark"));
  expect(localStorage.getItem(MARK)).toBeNull();
  await vi.waitFor(() => expect(seen()).toBe("dark"));
  await settle();
  expect(sent).toEqual([{ theme: "light" }, { theme: "dark" }]);
  expect(meTheme()).toBe("dark");
});

const CHOICES = ["light", "dark", "device"] as const;
const CHANGES = CHOICES.flatMap((from) =>
  CHOICES.flatMap((to) =>
    [false, true].flatMap((dark) => (["light", "dark"] as const).map((account) => ({ from, to, dark, account }))),
  ),
);

test.each(CHANGES)(
  "from $from to $to, the device dark: $dark, with $account on the account: the page follows the choice at once",
  async ({ from, to, dark, account }) => {
    device.set(dark);
    render(draw(app));
    act(() => chooseTheme(client, from));
    await settle();
    // As another device leaves it
    act(() => void client.setQueryData(["me"], { id: 1, theme: account }));
    await settle();
    act(() => chooseTheme(client, to));
    await settle();
    expect(seen()).toBe(to === "device" ? (dark ? "dark" : "light") : to);
  },
);

test("choices one after the other are sent in order, and one overtaken before it left isn't sent", async () => {
  let release!: () => void;
  write = () => new Promise((resolve) => (release = () => resolve(Response.json({}))));
  render(draw(app));
  act(() => chooseTheme(client, "dark"));
  await settle();
  write = taken;
  act(() => chooseTheme(client, "light"));
  act(() => chooseTheme(client, "dark"));
  act(() => chooseTheme(client, "light"));
  await vi.waitFor(() => expect(seen()).toBe("light"));
  release();
  await settle();
  expect(sent).toEqual([{ theme: "dark" }, { theme: "light" }]);
  expect(meTheme()).toBe("light");
});

test("a choice that can't be sent stays on the page, also over an older read, and isn't sent again by itself", async () => {
  write = lost;
  const { rerender } = render(draw(app));
  act(() => chooseTheme(client, "dark"));
  await settle();
  await act(() => client.refetchQueries({ queryKey: ["me"] }));
  rerender(draw(app));
  await settle();
  expect([seen(), reader().dataset.failed, meTheme()]).toEqual(["dark", "true", "dark"]);
  expect(sent).toHaveLength(1);
});

test("a read under way when the theme is stored doesn't bring the old one back", async () => {
  let read!: () => void;
  render(draw(app));
  vi.stubGlobal("fetch", async (request: Request) => {
    if (request.method !== "GET") return taken();
    await new Promise<void>((resolve) => (read = resolve));
    return Response.json({ id: 1, theme: "light" });
  });
  void client.refetchQueries({ queryKey: ["me"] });
  act(() => chooseTheme(client, "dark"));
  await settle();
  read();
  await settle();
  expect(meTheme()).toBe("dark");
});

test("nothing listens to the device after the last reader is gone", async () => {
  const { unmount } = render(draw(app));
  expect(device.listeners.size).toBeGreaterThan(0);
  unmount();
  expect(device.listeners.size).toBe(0);
});

test("without storage nothing is followed, and it isn't offered", () => {
  expect(canFollow()).toBe(true);
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(refuse);
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(refuse);
  vi.spyOn(Storage.prototype, "removeItem").mockImplementation(refuse);
  expect(canFollow()).toBe(false);
  expect(followedTheme()).toBeUndefined();
});
