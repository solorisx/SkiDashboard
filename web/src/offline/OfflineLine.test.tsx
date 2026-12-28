import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { createQueryClient } from "../app/queryClient";
import { Failed } from "../app/ui";
import { t } from "../messages";
import OfflineLine from "./OfflineLine";
import { offline } from "./state";

beforeEach(() => void vi.useFakeTimers({ now: new Date("2026-03-13T20:00:00Z") }));
afterEach(() => {
  cleanup();
  act(() => offline.set({ down: null, oldest: {} }));
  vi.useRealTimers();
  vi.unstubAllEnvs();
});

function show() {
  const client = createQueryClient();
  client.setQueryData(meQuery.queryKey, { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", read_again: false, polar: "off", polar_days: false, flags: { beta_tester: false, staff: false } });
  const router = createMemoryRouter([{ path: "*", element: <OfflineLine /> }]);
  const { container } = render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { container, router };
}

test("says since when, in the device's time zone, and only once that there is no signal", async () => {
  vi.stubEnv("TZ", "Asia/Tokyo");
  // In Tokyo it is 14 March, 05:00
  const oldest = { "/": Date.parse("2026-03-13T16:05:00Z"), "/areas": Date.parse("2026-03-12T05:05:00Z") };
  offline.set({ down: "offline", oldest });
  const { container, router } = show();
  expect(container.textContent).toBe("Offline · data from 01:05");
  expect(container.querySelector("svg")).not.toBeNull();
  const status = screen.getByRole("status");
  expect(status.textContent).toBe("Offline");
  await act(() => router.navigate("/areas"));
  expect(container.textContent).toBe("Offline · data from 12 Mar, 14:05");
  expect(screen.getByRole("status")).toBe(status);
  await act(() => router.navigate("/passes"));
  expect(container.textContent).toBe("Offline");
  act(() => offline.set({ down: "server", oldest }));
  await act(() => router.navigate("/"));
  expect(container.textContent).toBe("Can't reach Slopelog · data from 01:05");
  act(() => offline.set({ down: "waiting", oldest }));
  expect(container.textContent).toBe("Connecting to Slopelog… · data from 01:05");
  expect(container.querySelector("svg")).toBeNull();
  expect(screen.getByRole("status").textContent).toBe("Connecting to Slopelog…");
  act(() => offline.set({ down: null, oldest }));
  expect(container.textContent).toBe("Showing data from 01:05");
  expect(container.querySelector("svg")).toBeNull();
});

test.each([
  ["offline", t("app.offline")],
  ["server", t("app.unreachable")],
])("a page that isn't stored says so: %s", (code, text) => {
  const error = new ApiError(0, { code, message: code, fields: [] });
  render(<Failed error={error} retry={() => {}} />);
  expect(screen.getByRole("alert").textContent).toBe(text + t("app.retry"));
});

test("a page that is never stored shows as loading while the server is waited for, then says what is wrong", () => {
  const error = new ApiError(502);
  const { container } = render(<Failed error={error} retry={() => {}} />);
  expect(screen.getByRole("alert")).toBeDefined();
  act(() => offline.set({ down: "waiting", oldest: {} }));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(container.textContent).toBe(t("app.loading"));
  act(() => offline.set({ down: "server", oldest: {} }));
  expect(screen.getByRole("alert").textContent).toBe(t("app.error") + t("app.retry"));
});

test.each([500, 0])("while waiting another failure still shows: %i", (status) => {
  offline.set({ down: "waiting", oldest: {} });
  render(<Failed error={new ApiError(status)} retry={() => {}} />);
  expect(screen.getByRole("alert")).toBeDefined();
});
