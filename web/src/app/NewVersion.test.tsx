import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { t } from "../messages";
import { NewVersion } from "./NewVersion";

const worker = vi.hoisted(() => {
  const state = { shown: false, listener: () => {} };
  return {
    state,
    tell: () => state.listener(),
    newVersion: {
      subscribe: (next: () => void) => {
        state.listener = next;
        return () => state;
      },
      shown: () => state.shown,
      reload: vi.fn<() => void>(),
      close: vi.fn<() => void>(),
    },
  };
});
vi.mock("./worker", () => ({ newVersion: worker.newVersion }));

afterEach(cleanup);

test("says nothing until there is another build, takes no focus and acts only on a tap", () => {
  render(
    <>
      <main>
        <h1 tabIndex={-1}>{t("app.name")}</h1>
      </main>
      <input aria-label="field" />
      <NewVersion />
    </>,
  );
  const field = screen.getByRole("textbox");
  field.focus();
  // The live region is mounted before it has anything to say
  const region = document.querySelector('[aria-live="polite"]')!;
  expect(region.textContent).toBe("");

  act(() => {
    worker.state.shown = true;
    worker.tell();
  });
  expect(document.querySelector('[aria-live="polite"]')).toBe(region);
  expect(region.textContent).toContain(t("version.ready"));
  expect(document.activeElement).toBe(field);
  expect(worker.newVersion.reload).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: t("map.close") }));
  expect(worker.newVersion.close).toHaveBeenCalled();
  expect(document.activeElement).toBe(screen.getByRole("heading"));
  fireEvent.click(screen.getByRole("button", { name: t("version.reload") }));
  expect(worker.newVersion.reload).toHaveBeenCalled();
});
