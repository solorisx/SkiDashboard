import { cleanup, render } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, test } from "vitest";

import { t } from "../messages";

import { Lead } from "./look";

let bar: HTMLMetaElement;
let style: HTMLStyleElement;

beforeEach(() => {
  bar = document.head.appendChild(Object.assign(document.createElement("meta"), { name: "theme-color", content: "" }));
  // What design-tokens.css says, as far as the bar reads it
  style = document.head.appendChild(Object.assign(document.createElement("style"), { textContent: ":root{--sl-bg-page:#f8fafc}.sl-band{--sl-bg-page:#0f172a}" }));
});
afterEach(() => {
  cleanup();
  bar.remove();
  style.remove();
});

test("the browser's bar is dark while a band is shown, and the page's colour after it", async () => {
  const { unmount } = render(
    <Lead>
      <span />
    </Lead>,
  );
  expect(bar.content).toBe("#0f172a");
  unmount();
  await Promise.resolve();
  expect(bar.content).toBe("#f8fafc");
});

test.each([
  ["/", "days.title"],
  ["/areas", "areas.title"],
] as const)("the band of %s begins with the row of places", (path, name) => {
  const { container } = render(
    <MemoryRouter initialEntries={[path]}>
      <Lead>
        <h1>{t(name)}</h1>
      </Lead>
    </MemoryRouter>,
  );
  const row = container.querySelector(".sl-band nav")!;
  expect(row.getAttribute("aria-label")).toBe(t(name));
  expect(row.compareDocumentPosition(container.querySelector("h1")!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});
