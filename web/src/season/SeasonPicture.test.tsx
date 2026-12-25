import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { navigation, session } from "../api/client";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/season";
import { claim, wipe } from "../offline/wipe";
import { noCost, recap, type SeasonCost, seasonCost } from "./fixtures";
import { SeasonPicture } from "./SeasonPicture";

const png = (headers: Record<string, string> = {}) => new Response("png", { headers: { "Content-Type": "image/png", ...headers } });
const PICTURE = "/activities/insights/2025-2026/share-image/";

let asked: string[] = [];
let shared: ShareData[] = [];
const revoked: string[] = [];
let urls = 0;
const nothing = () => {};
/** What fetch answers when the server sent the request on to sign-in. */
const signIn = () =>
  Object.defineProperties(png({ "Content-Type": "text/html" }), {
    redirected: { value: true },
    url: { value: `${window.location.origin}/accounts/login/?next=x` },
  });

type Answers = { picture?: () => Response | Promise<Response>; cost?: SeasonCost; soFar?: boolean };

function show({ picture = () => png(), cost = seasonCost(), soFar = false }: Answers = {}) {
  vi.stubGlobal("fetch", async (request: Request | string) => {
    if (typeof request !== "string") return Response.json(cost);
    asked.push(request);
    return picture();
  });
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <SeasonPicture label="2025-2026" season={recap} soFar={soFar} />
    </QueryClientProvider>,
  );
}

/** A phone's share sheet, which answers as `share` does. */
function phone(share: () => Promise<void> = () => Promise.resolve()) {
  Object.defineProperty(navigator, "canShare", { configurable: true, value: (data: ShareData) => !!data.files?.length });
  Object.defineProperty(navigator, "share", {
    configurable: true,
    value: (data: ShareData) => {
      shared.push(data);
      return share();
    },
  });
}

const make = () => fireEvent.click(screen.getByRole("button", { name: t("recap.picture") }));
const picture = () => screen.findByRole<HTMLImageElement>("img");
const shareButton = () => screen.queryByRole("button", { name: "Share" });
const save = () => screen.queryByRole<HTMLAnchorElement>("link", { name: "Save" });
const toggle = () => screen.findByRole<HTMLInputElement>("checkbox", { name: "Add the cost of a ski day" });
const alerts = () => screen.queryAllByRole("alert").map((alert) => alert.textContent).join("");

beforeEach(() => {
  asked = [];
  shared = [];
  revoked.length = 0;
  URL.createObjectURL = () => `blob:${++urls}`;
  URL.revokeObjectURL = (url) => void revoked.push(url);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  delete (navigator as { canShare?: unknown }).canShare;
  delete (navigator as { share?: unknown }).share;
  localStorage.clear();
});

test("nothing is asked before the tap; then the picture without money, and only the file is shared", async () => {
  phone();
  show();
  expect(asked).toEqual([]);
  make();
  const img = await picture();
  expect(asked).toEqual([PICTURE]);
  expect(img.getAttribute("src")).toMatch(/^blob:/);
  expect((await toggle()).checked).toBe(false);
  fireEvent.click(shareButton()!);
  fireEvent.click(shareButton()!); // while the sheet is open
  await vi.waitFor(() => expect(shared).toHaveLength(1));
  expect(Object.keys(shared[0]!)).toEqual(["files"]);
  expect([shared[0]!.files![0]!.name, shared[0]!.files![0]!.type]).toEqual(["slopelog_season_2025-2026_summary.png", "image/png"]);
  // And again: still the one without money
  fireEvent.click(shareButton()!);
  await vi.waitFor(() => expect(shared).toHaveLength(2));
  expect(shared[1]!.files![0]).toBe(shared[0]!.files![0]);
  expect(asked).toEqual([PICTURE]);
  expect(save()).toBeNull();
  expect(alerts()).toBe("");
});

test("without a share sheet for files the picture is saved", async () => {
  show();
  make();
  const img = await picture();
  expect(shareButton()).toBeNull();
  expect(save()!.getAttribute("href")).toBe(img.getAttribute("src"));
  expect(save()!.getAttribute("download")).toBe("slopelog_season_2025-2026_summary.png");
});

test("the alt text says the figures, and the money only with the switch", async () => {
  show({ soFar: true });
  make();
  const alt = (await picture()).alt;
  expect(alt).toContain("Picture of season 2025/26 so far. 74 new pistes, 31 new lifts. 45 ski days in 6 areas.");
  expect(alt).toContain("Fictive Peak: 16 days, 6 new");
  expect(alt).toContain("Sampletal: 3 days. 1 more areas. 219\u202f060 m down");
  expect(alt).not.toContain("CHF");
  fireEvent.click(await toggle());
  await vi.waitFor(() => expect(screen.getByRole<HTMLImageElement>("img").alt).toContain("CHF\u00a041.09 a ski day"));
});

test("an amount that is only the lowest is said as such", async () => {
  show({ cost: { ...seasonCost(), from_lowest: true } });
  make();
  await picture();
  fireEvent.click(await toggle());
  await vi.waitFor(() => expect(screen.getByRole<HTMLImageElement>("img").alt).toContain("At least CHF\u00a041.09 a ski day"));
});

test("the switch loads again, and the other picture can't be shared meanwhile", async () => {
  phone();
  let answer: (response: Response) => void = nothing;
  let held = false;
  show({ picture: () => (held ? new Promise<Response>((resolve) => (answer = resolve)) : png()) });
  make();
  await picture();
  held = true;
  fireEvent.click(await toggle());
  expect(asked).toEqual([PICTURE, `${PICTURE}?cost=1`]);
  expect(shareButton()).toBeNull();
  expect(screen.queryByRole("img")).toBeNull();
  expect(revoked).toHaveLength(1);
  // Switched back before the answer is there: the released picture doesn't come back, the late one is dropped
  const late = answer;
  fireEvent.click(await toggle());
  expect(screen.queryByRole("img")).toBeNull();
  expect(shareButton()).toBeNull();
  answer(png());
  await picture();
  late(png());
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(asked).toEqual([PICTURE, `${PICTURE}?cost=1`, PICTURE]);
  expect(screen.getByRole<HTMLImageElement>("img").alt).not.toContain("CHF");
});

test("the switch is off again the next time, and there is none without a figure per day", async () => {
  const first = show();
  make();
  fireEvent.click(await toggle());
  await vi.waitFor(() => expect(asked).toContain(`${PICTURE}?cost=1`));
  first.unmount();
  asked = [];
  show();
  make();
  await picture();
  expect((await toggle()).checked).toBe(false);
  expect(asked).toEqual([PICTURE]);
  cleanup();
  show({ cost: noCost });
  make();
  await picture();
  expect(screen.queryByRole("checkbox")).toBeNull();
});

test("closing the sheet says nothing; a failed share offers to save", async () => {
  let error = new DOMException("closed", "AbortError");
  phone(() => Promise.reject(error));
  show();
  make();
  await picture();
  fireEvent.click(shareButton()!);
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect([alerts(), save()]).toEqual(["", null]);
  error = new DOMException("refused", "NotAllowedError");
  fireEvent.click(shareButton()!);
  await vi.waitFor(() => expect(alerts()).toBe("It couldn't be shared. Save it instead."));
  expect(save()).not.toBeNull();
  expect(shareButton()).not.toBeNull();
});

test.each([
  ["300", "5 minutes."],
  ["61", "2 minutes."],
  ["9", "1 minute."],
])("over the limit with Retry-After %s: try again in %s", async (seconds, text) => {
  show({ picture: () => new Response("", { status: 429, headers: { "Retry-After": seconds } }) });
  make();
  expect(await screen.findByText(`Too many pictures. Try again in ${text}`)).toBeTruthy();
  expect(screen.queryByRole("img")).toBeNull();
});

test.each([
  ["an error of the server", () => new Response("Error", { status: 500 })],
  ["a page instead of the picture", () => new Response("<html>", { headers: { "Content-Type": "text/html" } })],
  [
    "no answer",
    () => {
      throw new TypeError("Failed to fetch");
    },
  ],
])("%s: a line and Try again", async (_, broken) => {
  let ok = false;
  show({ picture: () => (ok ? png() : broken()) });
  make();
  await screen.findByText("The picture couldn't be made.");
  expect(screen.queryByRole("img")).toBeNull();
  ok = true;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await picture();
});

test("offline nothing is asked, and Try again works once there is a signal", async () => {
  const online = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
  show();
  make();
  await screen.findByText("The picture needs a signal.");
  expect(asked).toEqual([]);
  online.mockReturnValue(true);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await picture();
});

test("a session that ended leads to sign-in, and somebody else's picture is not shown", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  const ended = vi.spyOn(session, "ended").mockImplementation(() => {});
  show({ picture: signIn });
  make();
  await vi.waitFor(() => expect(assign).toHaveBeenCalledOnce());
  expect(ended).toHaveBeenCalledOnce();
  cleanup();

  const other = vi.spyOn(session, "other").mockImplementation(() => {});
  await claim(1, false);
  show({ picture: () => png({ "X-Slopelog-User": "2" }) });
  make();
  await vi.waitFor(() => expect(other).toHaveBeenCalledOnce());
  expect(screen.queryByRole("img")).toBeNull();
  await wipe();
});
