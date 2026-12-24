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
      <input aria-label="field" />
      <NewVersion />
    </>,
  );
  const field = screen.getByRole("textbox");
  field.focus();
  expect(screen.queryByRole("status")).toBeNull();

  act(() => {
    worker.state.shown = true;
    worker.tell();
  });
  expect(screen.getByRole("status").textContent).toContain(t("version.ready"));
  expect(document.activeElement).toBe(field);
  expect(worker.newVersion.reload).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: t("version.close") }));
  expect(worker.newVersion.close).toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: t("version.reload") }));
  expect(worker.newVersion.reload).toHaveBeenCalled();
});
