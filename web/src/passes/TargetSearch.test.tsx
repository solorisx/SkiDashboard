import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/passes";
import { type Target, TargetSearch } from "./TargetSearch";

const asked: string[] = [];
let areas: { id: number; name: string }[] = [];
let failing = false;
const submitted = vi.fn<() => void>();

function Form() {
  const [value, setValue] = useState<Target | null>(null);
  return (
    <form onSubmit={submitted}>
      <TargetSearch value={value} onChange={setValue} season="2025-2026" />
    </form>
  );
}

function show() {
  asked.length = 0;
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname, search } = new URL(request.url);
    if (pathname === "/api/v1/networks") {
      return Response.json([
        { id: 1, name: "Fictive Zürs d’Or Card", areas: 2 },
        { id: 2, name: "Other Card", areas: 1 },
      ]);
    }
    asked.push(search);
    return failing ? Response.json({}, { status: 400 }) : Response.json(areas);
  });
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createMemoryRouter([{ path: "*", element: <Form /> }])} />
    </QueryClientProvider>,
  );
}

const input = () => screen.getByRole("searchbox", { name: t("form.target") }) as HTMLInputElement;
const type = (value: string) => fireEvent.change(input(), { target: { value } });
const rows = () => [...document.querySelectorAll("[data-results] button")].map((found) => found.textContent);

afterEach(() => {
  cleanup();
  failing = false;
  areas = [];
});

test("networks first, then areas of the current season; accents and apostrophes don't matter", async () => {
  areas = [{ id: 7, name: "Zurs Meadow" }];
  show();
  type("zu");
  await vi.waitFor(() => expect(rows()).toEqual(["Fictive Zürs d’Or Card2 ski areas", "Zurs Meadow"]));
  expect(asked).toEqual(["?q=zu&season=2025-2026"]);
  expect(document.querySelector("output")!.textContent).toBe("2 results");
  areas = [];
  type("ZURS D'OR");
  await vi.waitFor(() => expect(rows()).toEqual(["Fictive Zürs d’Or Card2 ski areas"]));
});

test("one letter searches nothing", async () => {
  show();
  type("z");
  await new Promise((resolve) => setTimeout(resolve, 350));
  expect([rows(), asked]).toEqual([[], []]);
});

test("choosing shows the name; Change empties the field again, with the focus moving along", async () => {
  areas = [{ id: 7, name: "Zurs Meadow" }];
  show();
  type("meadow");
  fireEvent.click(await screen.findByRole("button", { name: "Zurs Meadow" }));
  const change = screen.getByRole("button", { name: t("form.changeTargetWhat") });
  expect(document.querySelector("[data-chosen]")!.textContent).toContain("Zurs MeadowSki area");
  expect(document.activeElement).toBe(change);
  fireEvent.click(change);
  expect(input().value).toBe("");
  expect(document.activeElement).toBe(input());
});

test("Enter doesn't send the form around", () => {
  show();
  expect(fireEvent.keyDown(input(), { key: "Enter" })).toBe(false);
  expect(submitted).not.toHaveBeenCalled();
});

test("nothing found, with the way to what is covered", async () => {
  show();
  type("qqq");
  expect((await screen.findByRole("link", { name: t("day.coverage") })).getAttribute("href")).toBe("/coverage/");
  expect(screen.getByRole("link", { name: t("form.passes") }).getAttribute("href")).toBe("/coverage/passes/");
  expect(document.querySelector("output")!.textContent).toBe(t("form.none"));
});

test("a failed search offers another try", async () => {
  failing = true;
  show();
  type("meadow");
  const retry = await screen.findByRole("button", { name: t("app.retry") });
  failing = false;
  areas = [{ id: 7, name: "Zurs Meadow" }];
  fireEvent.click(retry);
  await vi.waitFor(() => expect(rows()).toEqual(["Zurs Meadow"]));
});
