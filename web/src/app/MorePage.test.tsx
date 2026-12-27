import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { t } from "../messages";
import * as wipe from "../offline/wipe";
import { MorePage } from "./MorePage";

afterEach(cleanup);

test("leads to badges and most ridden, the screens of this app, the trips and signing out", () => {
  render(
    <MemoryRouter>
      <MorePage />
    </MemoryRouter>,
  );
  expect(screen.getAllByRole("link").map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
    [t("badges.title"), "/areas/badges"],
    [t("most.title"), "/areas/most-ridden"],
    [t("more.import"), "/import"],
    [t("more.trips"), "/trips"],
    [t("more.settings"), "/settings"],
    [t("feedback.title"), "/feedback"],
    [t("more.signOut"), "/accounts/logout/"],
    [t("more.coverage"), "/coverage/"],
    [t("more.passes"), "/coverage/passes/"],
    [t("more.privacy"), "/privacy/"],
    [t("more.terms"), "/terms/"],
  ]);
});

test("the rows of badges, most ridden and the trips go where the rail has them, and only those", () => {
  render(
    <MemoryRouter>
      <MorePage />
    </MemoryRouter>,
  );
  const rows = screen.getAllByRole("listitem").filter((item) => item.className.includes("min-[992px]:hidden"));
  expect(rows.map((item) => item.textContent)).toEqual([t("badges.title"), t("most.title"), t("more.trips")]);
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

test("names the commit of the page below the links", () => {
  const tag = document.head.appendChild(Object.assign(document.createElement("meta"), { name: "app-commit" }));
  tag.content = "d0d24d30";
  render(
    <MemoryRouter>
      <MorePage />
    </MemoryRouter>,
  );
  const version = screen.getByText(t("more.version", { commit: "d0d24d30" }));
  expect(version.textContent).toBe("Version d0d24d30");
  expect(screen.getByRole("link", { name: t("more.terms") }).parentElement!.nextElementSibling).toBe(version);
  tag.remove();
});

test("says nothing of a version if the page names no commit", () => {
  render(
    <MemoryRouter>
      <MorePage />
    </MemoryRouter>,
  );
  expect(screen.queryByText(/Version/)).toBeNull();
});

test.each([
  ["tag", "Page width corrected: by the tag, 21 Dec 2026, "],
  ["reload", "Page width corrected: by reloading, 21 Dec 2026, "],
  ["both", "Page width corrected: by reloading and the tag, 21 Dec 2026, "],
  ["none", "Page width not corrected (980 of 412), 21 Dec 2026, "],
])("says under the version what put the width right: %s", (step, text) => {
  localStorage.setItem("slopelog-width", JSON.stringify({ step, at: "2026-12-21T12:00:00Z", layout: 980, screen: 412 }));
  render(
    <MemoryRouter>
      <MorePage />
    </MemoryRouter>,
  );
  expect(screen.getByText(/^Page width/).textContent).toContain(text);
  localStorage.clear();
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
