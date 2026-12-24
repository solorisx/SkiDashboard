/** The current app's note, run as its pages run it: after the script that clears what others left on the device. */
import { readFileSync } from "node:fs";

import { afterEach, beforeEach, expect, test, vi } from "vitest";

const include = (name: string) => readFileSync(`../core/templates/includes/${name}.html`, "utf8");
const script = (name: string, user: number) =>
  /<script>([\s\S]*)<\/script>/.exec(include(name))![1]!.replace(`{{ request.user.pk|stringformat:"d" }}`, String(user));
const run = (code: string) => new Function("document", code);

/** A page of the current app for `user`: the head's script, then the note and its script. */
function page(user: number) {
  run(script("device_owner", user))(document);
  document.body.innerHTML = /<div[\s\S]*?<\/div>/.exec(include("read_again"))![0];
  const note = document.querySelector("[data-read-again]")!;
  // `currentScript` is null for a script that is run like this
  run(script("read_again", user))({ currentScript: { previousElementSibling: note } });
  return document.querySelector<HTMLElement>("[data-read-again]");
}
const refuse = () => {
  throw new DOMException("refused");
};
const close = () => document.querySelector<HTMLButtonElement>("[data-read-again] button")!.click();

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal("caches", { keys: async () => [], delete: async () => true });
});
afterEach(() => {
  document.body.innerHTML = "";
  localStorage.clear();
});

test("shown, closed, and still closed on the next page", () => {
  const note = page(1)!;
  expect(note.classList.contains("d-none")).toBe(false);
  expect(note.classList.contains("d-flex")).toBe(true);
  close();
  expect(document.querySelector("[data-read-again]")).toBeNull();
  expect(page(1)).toBeNull();
});

test("closed in the new app: not shown in the current one", () => {
  localStorage.setItem("slopelog-owner", "1");
  localStorage.setItem("slopelog-read-again", "closed");
  expect(page(1)).toBeNull();
});

test("somebody else on the same device is told again", () => {
  page(1);
  close();
  expect(page(2)).not.toBeNull();
});

test("without storage it shows and closes without an error", () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(refuse);
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(refuse);
  expect(page(1)!.classList.contains("d-flex")).toBe(true);
  close();
  expect(document.querySelector("[data-read-again]")).toBeNull();
});
