import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { navigation } from "../api/client";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { SettingsRoute } from "./SettingsRoute";

vi.mock("./SettingsPage", () => {
  throw new Error("no part");
});

afterEach(cleanup);

test("a part that doesn't load: named, with another try, and then a reload", async () => {
  vi.stubGlobal("fetch", async () => Response.json({ id: 1 }));
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  render(
    <QueryClientProvider client={createQueryClient()}>
      <SettingsRoute />
    </QueryClientProvider>,
  );
  expect(screen.getByRole("heading", { level: 1, name: t("more.settings") })).toBeDefined();
  fireEvent.click(await screen.findByRole("button", { name: t("app.retry") }));
  await vi.waitFor(() => expect(assign).toHaveBeenCalled());
});
