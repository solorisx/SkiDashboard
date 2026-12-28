import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { meQuery } from "../api/me";
import { t } from "../messages";
import * as wipe from "../offline/wipe";
import { MorePage } from "./MorePage";

afterEach(cleanup);

/** `staff` as `/me` has said it before; left out, `/me` isn't there. */
function show(staff?: boolean) {
  const client = new QueryClient();
  if (staff !== undefined) client.setQueryData(meQuery.queryKey, { flags: { beta_tester: false, staff } } as never);
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/more"]}>
        <MorePage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

test("leads to the places of the rail in its order, the screens of this app and signing out", () => {
  show();
  expect(screen.getAllByRole("link").map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
    [t("nav.season"), "/season"],
    [t("more.trips"), "/trips"],
    [t("badges.title"), "/areas/badges"],
    [t("nav.most"), "/areas/most-ridden"],
    [t("more.import"), "/import"],
    [t("more.settings"), "/settings"],
    [t("feedback.title"), "/feedback"],
    [t("more.signOut"), "/accounts/logout/"],
    [t("more.coverage"), "/coverage/"],
    [t("more.passes"), "/coverage/passes/"],
    [t("more.privacy"), "/privacy/"],
    [t("more.terms"), "/terms/"],
  ]);
});

test("the rows of the places go where the rail has them, and only those", () => {
  show();
  const rows = screen.getAllByRole("listitem").filter((item) => item.className.includes("min-[992px]:hidden"));
  expect(rows.map((item) => item.textContent)).toEqual([t("nav.season"), t("more.trips"), t("badges.title"), t("nav.most")]);
});

test("every row has an icon that a screen reader doesn't hear", () => {
  show();
  const rows = screen.getAllByRole("listitem").map((item) => item.querySelectorAll('svg[aria-hidden="true"]').length);
  expect(rows).toEqual(Array.from({ length: 8 }, () => 1));
});

test("leads staff to the admin, a page of the site, in a row with an icon before signing out", () => {
  show(true);
  const links = screen.getAllByRole("link");
  const admin = screen.getByRole("link", { name: t("more.admin") });
  expect(admin.getAttribute("href")).toBe("/admin/");
  expect(admin.getAttribute("target")).toBeNull();
  expect(links[links.indexOf(admin) + 1]!.textContent).toBe(t("more.signOut"));
  expect(admin.querySelectorAll('svg[aria-hidden="true"]')).toHaveLength(1);
});

test.each([
  ["not staff", false],
  ["without /me", undefined],
])("no row for the admin, and no request: %s", async (_, staff) => {
  const sent = vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("no request expected"));
  show(staff);
  await new Promise((done) => setTimeout(done));
  expect(screen.queryByRole("link", { name: t("more.admin") })).toBeNull();
  expect(sent).not.toHaveBeenCalled();
  sent.mockRestore();
});

test("is named and takes the focus", async () => {
  show();
  const heading = screen.getByRole("heading", { level: 1, name: t("nav.more") });
  await expect.poll(() => document.activeElement).toBe(heading);
  expect(document.title).toBe("More – Slopelog");
});

test("ends with the mark and the name, the picture silent", () => {
  show();
  const end = screen.getByText(t("app.name")).parentElement!;
  expect(end.nextElementSibling).toBeNull();
  expect([...end.querySelectorAll("img")].map((mark) => mark.getAttribute("alt"))).toEqual(["", ""]);
});

test("names the commit of the page below the links", () => {
  const tag = document.head.appendChild(Object.assign(document.createElement("meta"), { name: "app-commit" }));
  tag.content = "d0d24d30";
  show();
  const version = screen.getByText(t("more.version", { commit: "d0d24d30" }));
  expect(version.textContent).toBe("Version d0d24d30");
  expect(screen.getByRole("link", { name: t("more.terms") }).parentElement!.nextElementSibling).toBe(version);
  tag.remove();
});

test("says nothing of a version if the page names no commit", () => {
  show();
  expect(screen.queryByText(/Version/)).toBeNull();
});

test.each([
  ["tag", "Page width corrected: by the tag, 21 Dec 2026, "],
  ["reload", "Page width corrected: by reloading, 21 Dec 2026, "],
  ["both", "Page width corrected: by reloading and the tag, 21 Dec 2026, "],
  ["none", "Page width not corrected (980 of 412), 21 Dec 2026, "],
])("says under the version what put the width right: %s", (step, text) => {
  localStorage.setItem("slopelog-width", JSON.stringify({ step, at: "2026-12-21T12:00:00Z", layout: 980, screen: 412 }));
  show();
  expect(screen.getByText(/^Page width/).textContent).toContain(text);
  localStorage.clear();
});

test("has the part that signs out without a signal before the tap; without it nothing breaks", async () => {
  const load = vi.spyOn(wipe, "signedOut").mockRejectedValue(new Error("not stored"));
  show();
  expect(load).toHaveBeenCalledOnce();
  await Promise.resolve();
  expect(screen.getByRole("link", { name: t("more.signOut") })).toBeDefined();
  load.mockRestore();
});
