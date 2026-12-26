import { expect, test, vi } from "vitest";

import { mistakes } from "../messages/check";
import { badgeName } from "./Medals";

const german = vi.hoisted(() => ({
  "badges.name.places.25": "{place}: ein Viertel der Skigebiete",
  "badges.name.places.50": "{place}: die Hälfte der Skigebiete",
  "badges.name.places.100": "{place}: jedes Skigebiet",
  "badges.the": "",
}));
vi.mock("../messages/en/badges", async (original) => {
  const { badges } = await original<typeof import("../messages/en/badges")>();
  return { badges: { ...badges, ...german } };
});

const place = (code: string, name_en: string) => ({ code, name: name_en, name_en, name_de: name_en, name_fr: name_en });

test("the made-up catalogue could be a real one", async () => {
  const { badges } = await vi.importActual<typeof import("../messages/en/badges")>("../messages/en/badges");
  expect(mistakes(badges, german, "de")).toEqual([]);
});

test.each([
  [25, "Netherlands: ein Viertel der Skigebiete"],
  [50, "Netherlands: die Hälfte der Skigebiete"],
  [100, "Netherlands: jedes Skigebiet"],
])("a place that has an article in English, step %i", (step, text) => {
  expect(badgeName({ family: "country", step, place: place("NL", "Netherlands") })).toBe(text);
});

test("a place without one", () => {
  expect(badgeName({ family: "region", step: 100, place: place("CH-VS", "Wallis") })).toBe("Wallis: jedes Skigebiet");
});
