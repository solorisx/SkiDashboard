import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { t } from "../messages";
import * as wipe from "../offline/wipe";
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
    [t("more.home"), "/home/"],
    [t("more.settings"), "/settings"],
    [t("feedback.title"), "/feedback"],
    [t("more.signOut"), "/accounts/logout/"],
    [t("more.coverage"), "/coverage/"],
    [t("more.privacy"), "/privacy/"],
    [t("more.terms"), "/terms/"],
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

test("has the part that signs out without a signal before the tap; without it nothing breaks", async () => {
  const load = vi.spyOn(wipe, "signedOut").mockRejectedValue(new Error("not stored"));
  render(
    <MemoryRouter>
      <MorePage />
    </MemoryRouter>,
  );
  expect(load).toHaveBeenCalledOnce();
  await Promise.resolve();
  expect(screen.getByRole("link", { name: t("more.signOut") })).toBeDefined();
  load.mockRestore();
});
