import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { navigation } from "../api/client";
import { t } from "../messages";
import { createQueryClient } from "./queryClient";
import { routes } from "./routes";

const me = { id: 1, display_name: "Lea", theme: "dark", time_zone: "Europe/Zurich", flags: { beta_tester: false } };

function show(status: number, body: unknown, path = "/") {
  vi.stubGlobal("fetch", async (request: Request) =>
    request.url.includes("/api/v1/days")
      ? Response.json({ items: [], count: 0 })
      : Response.json(body, { status }),
  );
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createMemoryRouter(routes, { initialEntries: [path] })} />
    </QueryClientProvider>,
  );
}

beforeEach(() => document.documentElement.classList.remove("dark"));
afterEach(cleanup);

test("shows the user and follows the profile theme", async () => {
  show(200, me);
  expect(await screen.findByRole("heading", { name: t("days.title") })).toBeDefined();
  expect(document.documentElement.classList.contains("dark")).toBe(true);
});

test("an unknown path shows the not-found page", async () => {
  show(200, me, "/nope");
  expect(await screen.findByText(t("app.notFound"))).toBeDefined();
});

test("a 404 from the API links to the current app", async () => {
  show(404, {});
  expect((await screen.findByRole("link")).getAttribute("href")).toBe("/home/");
});

test("other errors offer a retry", async () => {
  show(400, {});
  expect(await screen.findByRole("button", { name: t("app.retry") })).toBeDefined();
});

test("stays on loading while signing in", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  show(401, {});
  await vi.waitFor(() => expect(assign).toHaveBeenCalled());
  expect(screen.getByText(t("app.loading"))).toBeDefined();
});
