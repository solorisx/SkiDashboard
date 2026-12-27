import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { ApiError } from "../api/client";
import { createQueryClient } from "../app/queryClient";
import { t, tn } from "../messages/settings";
import { DisconnectQuestion, Disconnected, removalInterval, type SourceDays, useDisconnect } from "./Disconnect";

const KEY = ["a source"];
const source = "Polar";

/** What the server would answer, what was sent to it, and what a `send` does. */
let server: SourceDays;
let sent: boolean[] = [];
let reply: (days: boolean) => Promise<null>;
let client: ReturnType<typeof createQueryClient>;
let offline = false;

const read = () => {
  if (offline) throw new TypeError("Failed to fetch");
  return { ...server };
};

/** As a page uses it. */
function Page({ note }: { note?: string }) {
  const { data } = useQuery({ queryKey: KEY, queryFn: read, refetchInterval: (query) => removalInterval(query.state.data) });
  const remove = useDisconnect<SourceDays, null>(KEY, (days) => {
    sent.push(days);
    return reply(days);
  });
  if (!data) return null;
  return data.connected ? (
    <DisconnectQuestion source={source} data={data} remove={remove} />
  ) : (
    <Disconnected source={source} data={data} remove={remove} note={note} />
  );
}

/** By default the server does it, and the days are gone at once or are being deleted. */
function show(data: SourceDays, note?: string) {
  server = data;
  offline = false;
  sent = [];
  reply = async (days) => {
    server = { ...server, connected: false, removing: days };
    return null;
  };
  client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <Page {...(note ? { note } : {})} />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const press = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const open = async () => fireEvent.click(await screen.findByRole("button", { name: t("source.disconnect", { source }) }));
const box = () => screen.getByRole<HTMLInputElement>("checkbox");
const yes = () => press(t("source.disconnectYes"));
const status = () => screen.getByRole("status");

test("the box is ticked whenever the question opens, its text read with it, and the safe answer has the focus", async () => {
  show({ connected: true, days: 42 });
  await open();
  expect(box().checked).toBe(true);
  expect(screen.getByRole("checkbox", { name: tn("source.box", 42, { source }) })).toBeDefined();
  expect(document.getElementById(box().getAttribute("aria-describedby")!)!.textContent).toBe(t("source.lost"));
  // The deletion is heard with the question and with its answer
  const said = `${t("source.stops")} ${tn("source.box", 42, { source })} ${t("source.lost")}`;
  expect(screen.getByRole("region", { description: said })).toBeDefined();
  expect(screen.getByRole("button", { name: t("source.disconnectYes"), description: said })).toBeDefined();
  expect(screen.queryByText(t("source.stay"), { exact: false })).toBeNull();
  expect(document.activeElement?.textContent).toBe(t("source.keep"));
  fireEvent.click(box());
  expect(screen.queryByText(t("source.lost"))).toBeNull();
  expect(screen.getByRole("button", { name: t("source.disconnectYes"), description: `${t("source.stops")} ${t("source.stay")}` })).toBeDefined();
  press(t("source.keep"));
  await open();
  expect(box().checked).toBe(true);
  expect(sent).toEqual([]);
});

test("without a membership it says how much comes back", async () => {
  show({ connected: true, days: 3, first_import_days: 365 });
  await open();
  expect(screen.getByText(t("source.onlyRecent", { days: "365" }))).toBeDefined();
});

test.each([0, undefined])("with %s days there is no box, and nothing is deleted", async (days) => {
  show({ connected: true, ...(days === undefined ? {} : { days }) });
  await open();
  expect(screen.queryByRole("checkbox")).toBeNull();
  yes();
  await vi.waitFor(() => expect(sent).toEqual([false]));
});

test("unticked: nothing is deleted, the days stay and can be deleted later", async () => {
  show({ connected: true, days: 2 });
  await open();
  fireEvent.click(box());
  yes();
  await vi.waitFor(() => expect(status().textContent).toBe(t("source.gone", { source })));
  expect(sent).toEqual([false]);
  expect(document.activeElement).toBe(status());
  expect(screen.getByText(tn("source.kept", 2, { source }))).toBeDefined();
});

test("ticked: sent once after a double tap, followed until the days are gone", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  show({ connected: true, days: 42 });
  await open();
  client.setQueryData(["days", 1], {});
  const confirm = screen.getByRole("button", { name: t("source.disconnectYes") });
  act(() => {
    confirm.click();
    confirm.click();
  });
  await vi.waitFor(() => expect(status().textContent).toBe(t("source.removing", { source })));
  expect(sent).toEqual([true]);
  expect(client.getQueryData(["days", 1])).toBeUndefined();
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
  // Read meanwhile: asked again once the days are gone
  client.setQueryData(["days", 1], {});
  server = { connected: false, days: 0, removing: false };
  await act(() => vi.advanceTimersByTimeAsync(5000));
  await vi.waitFor(() => expect(status().textContent).toBe(t("source.disconnected", { source })));
  expect(client.getQueryData(["days", 1])).toBeUndefined();
  expect(screen.queryByRole("button")).toBeNull();
});

test("a removal that already runs is said without taking the focus; days left over get their line", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  show({ connected: false, days: 5, removing: true });
  await vi.waitFor(() => expect(status().textContent).toBe(t("source.removing", { source })));
  expect(document.activeElement).not.toBe(status());
  expect(screen.queryByRole("button")).toBeNull();
  server = { connected: false, days: 5, removing: false };
  await act(() => vi.advanceTimersByTimeAsync(5000));
  await vi.waitFor(() => expect(screen.getByRole("button", { name: tn("source.delete", 5) })).toBeDefined());
});

test("nothing is said about a source without days", async () => {
  show({ connected: false, days: 0 });
  await act(async () => {});
  expect(document.body.textContent).toBe("");
});

test("kept days are asked about, without a box, and then deleted", async () => {
  show({ connected: false, days: 1 });
  await vi.waitFor(() => screen.getByText(tn("source.kept", 1, { source })));
  press(tn("source.delete", 1));
  expect(screen.getByText(tn("source.deleteTitle", 1))).toBeDefined();
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(document.activeElement?.textContent).toBe(tn("source.keepDays", 1));
  press(tn("source.keepDays", 1));
  expect(document.activeElement?.textContent).toBe(tn("source.delete", 1));
  expect(sent).toEqual([]);
  press(tn("source.delete", 1));
  press(tn("source.delete", 1));
  await vi.waitFor(() => expect(status().textContent).toBe(t("source.removing", { source })));
  expect(sent).toEqual([true]);
  expect(document.activeElement).toBe(status());
});

test.each([
  ["a lost answer", () => new TypeError("Failed to fetch"), "settings.unknown"],
  ["busy", () => new ApiError(503, { code: "busy", message: "", fields: [] }), "source.busy"],
  ["a server error", () => new ApiError(500), "settings.failed"],
] as const)("%s is said, and nothing claims to be deleted", async (_, error, key) => {
  show({ connected: true, days: 4 });
  reply = () => Promise.reject(error());
  await open();
  yes();
  await vi.waitFor(() => expect(screen.getByRole("alert").textContent).toBe(t(key)));
  expect(screen.queryByRole("status")).toBeNull();
  // And once more
  yes();
  await vi.waitFor(() => expect(sent).toEqual([true, true]));
});

test.each([true, false])("a removal that can't be queued, from the question %s: the line with the days and the error", async (connected) => {
  show({ connected, days: 7 });
  reply = () => {
    server = { ...server, connected: false };
    return Promise.reject(new ApiError(500, { code: "not_removed", message: "", fields: [] }));
  };
  if (connected) {
    await open();
    yes();
  } else {
    await vi.waitFor(() => screen.getByRole("button", { name: tn("source.delete", 7) }));
    press(tn("source.delete", 7));
    press(tn("source.delete", 7));
  }
  await vi.waitFor(() => expect(document.activeElement?.textContent).toBe(t("settings.failed")));
  expect(screen.getByText(tn("source.kept", 7, { source }))).toBeDefined();
  expect(screen.queryByRole("status")).toBeNull();
});

test("what the page has to say comes instead of that the days stay", async () => {
  show({ connected: true, days: 2 }, "a note");
  await open();
  yes();
  await vi.waitFor(() => expect(status().textContent).toBe(`a note${t("source.removing", { source })}`));
});

test("days that arrive while the question is open get an unticked box", async () => {
  show({ connected: true, days: 0 });
  await open();
  server = { connected: true, days: 5 };
  await act(() => client.invalidateQueries({ queryKey: KEY }));
  expect((await screen.findByRole<HTMLInputElement>("checkbox")).checked).toBe(false);
  yes();
  await vi.waitFor(() => expect(sent).toEqual([false]));
});

test("connected meanwhile elsewhere: deleting kept days sends nothing and the connection shows", async () => {
  show({ connected: false, days: 3 });
  await vi.waitFor(() => screen.getByRole("button", { name: tn("source.delete", 3) }));
  press(tn("source.delete", 3));
  server = { connected: true, days: 3 };
  press(tn("source.delete", 3));
  await open();
  expect(sent).toEqual([]);
  expect(screen.queryByRole("status")).toBeNull();
  // The question of the new connection answers as usual
  expect(box().checked).toBe(true);
  yes();
  await vi.waitFor(() => expect(sent).toEqual([true]));
});

test("kept days can't be read again: nothing is sent, and that is said", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  show({ connected: false, days: 3 });
  await vi.waitFor(() => screen.getByRole("button", { name: tn("source.delete", 3) }));
  press(tn("source.delete", 3));
  offline = true;
  press(tn("source.delete", 3));
  await act(() => vi.advanceTimersByTimeAsync(10_000));
  await vi.waitFor(() => expect(screen.getByRole("alert").textContent).toBe(t("settings.offline")));
  expect(sent).toEqual([]);
});
