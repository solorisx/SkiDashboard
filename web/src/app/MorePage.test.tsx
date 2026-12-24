import { cleanup, createEvent, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { navigation } from "../api/client";
import { t } from "../messages";
import { MorePage } from "./MorePage";

afterEach(cleanup);

test("leads to the screens of the current app, and to signing out", () => {
  render(
    <MemoryRouter>
      <MorePage />
    </MemoryRouter>,
  );
  expect(screen.getAllByRole("link").map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
    [t("more.import"), "/import"],
    [t("more.trips"), "/trips/"],
    [t("more.settings"), "/accounts/profile/"],
    [t("more.home"), "/home/"],
    [t("feedback.title"), "/feedback"],
    [t("more.signOut"), "/accounts/logout/"],
  ]);
});

test("is named and takes the focus", async () => {
  render(
    <MemoryRouter>
      <MorePage />
    </MemoryRouter>,
  );
  const heading = screen.getByRole("heading", { level: 1, name: t("nav.more") });
  await expect.poll(() => document.activeElement).toBe(heading);
  expect(document.title).toBe("More – Slopelog");
});

test("ends with the mark and the name, the picture silent", () => {
  render(
    <MemoryRouter>
      <MorePage />
    </MemoryRouter>,
  );
  const end = screen.getByText(t("app.name")).parentElement!;
  expect(end.nextElementSibling).toBeNull();
  expect([...end.querySelectorAll("img")].map((mark) => mark.getAttribute("alt"))).toEqual(["", ""]);
});

test("signing out leaves the page only once the device is clear", async () => {
  const names = new Set(["slopelog-data-1-a.js"]);
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  vi.stubGlobal("caches", { keys: () => held.then(() => [...names]), delete: async (name: string) => names.delete(name) });
  localStorage.setItem("slopelog-owner", "1");
  sessionStorage.setItem("import-unsent:1", "2");
  const left: unknown[] = [];
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => void left.push([localStorage.length, sessionStorage.length, names.size]));
  render(
    <MemoryRouter>
      <MorePage />
    </MemoryRouter>,
  );
  const link = screen.getByRole("link", { name: t("more.signOut") });
  const click = createEvent.click(link);
  fireEvent(link, click);
  expect(click.defaultPrevented).toBe(true);
  await new Promise((resolve) => setTimeout(resolve, 10));
  expect(left).toEqual([]);
  release();
  await vi.waitFor(() => expect(left).toEqual([[0, 0, 0]]));
  expect(assign).toHaveBeenCalledWith("http://localhost/accounts/logout/");
});

test("opened in another tab, the sign-out page leaves this one as it is", () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  localStorage.setItem("slopelog-owner", "1");
  render(
    <MemoryRouter>
      <MorePage />
    </MemoryRouter>,
  );
  const link = screen.getByRole("link", { name: t("more.signOut") });
  for (const key of ["ctrlKey", "metaKey", "shiftKey"]) {
    const click = createEvent.click(link, { [key]: true });
    // jsdom can't follow it
    link.addEventListener("click", (event) => event.preventDefault(), { once: true });
    fireEvent(link, click);
  }
  expect(assign).not.toHaveBeenCalled();
  expect(localStorage.length).toBe(1);
  localStorage.clear();
});
