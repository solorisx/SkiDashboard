import { expect, test } from "vitest";

import { t, translator } from ".";
import { mistakes } from "./check";
import { app } from "./en/app";
import { LANGUAGES } from "./language";
import type { Texts } from "./types";

type Catalogue = Record<string, string>;
/** Every catalogue of every language that has files, by `<language>/<name>`. */
const files = Object.fromEntries(
  Object.entries(import.meta.glob<Record<string, Catalogue>>("./{en,de,fr}/*.ts", { eager: true })).map(
    ([path, exports]) => [path.slice(2, -3), Object.values(exports)[0]!],
  ),
);

test("fills in parameters", () => {
  expect(t("days.season", { season: "2025/26" })).toBe("Season 2025/26");
});

test("no key stands in two catalogues", () => {
  for (const language of LANGUAGES) {
    const keys = Object.entries(files)
      .filter(([name]) => name.startsWith(`${language}/`))
      .flatMap(([, texts]) => Object.keys(texts));
    expect(keys.filter((key, at) => keys.indexOf(key) !== at)).toEqual([]);
  }
  expect(Object.keys(files).length).toBeGreaterThan(10);
});

test("every catalogue of every language is in order", () => {
  for (const language of LANGUAGES) {
    for (const [name, texts] of Object.entries(files)) {
      const [own, file] = name.split("/");
      if (own !== language) continue;
      expect({ name, found: mistakes(files[`en/${file}`]!, texts, language) }).toEqual({ name, found: [] });
    }
  }
});

const english = { hello: "Hello {name}", "day.one": "{count} day", "day.other": "{count} days" };
const german = { hello: "Hallo {name}", "day.one": "{count} Tag", "day.other": "{count} Tage" };

test.each([
  ["another name", { hello: "Hallo {nom}" }, "hello: other {names} than in English"],
  ["a name too few", { hello: "Hallo" }, "hello: other {names} than in English"],
  ["no .other", { "day.one": "{count} Tag" }, "day.one: no .other"],
  ["ß", { hello: "Grüße {name}" }, "hello: has ß"],
  ["an empty text", { hello: " " }, "hello: empty"],
])("the checker finds %s", (_, texts, found) => {
  expect(mistakes(english, texts, "de")).toEqual([found]);
});

test("only the article before a place may be empty", () => {
  expect(mistakes({ "badges.the": "the {place}" }, { "badges.the": "" }, "de")).toEqual([]);
  expect(mistakes({ "badges.the": "the {place}" }, { "badges.the": " " }, "de")).toEqual(["badges.the: empty"]);
});

test("the checker passes a good catalogue, and ß outside German", () => {
  expect(mistakes(english, german, "de")).toEqual([]);
  expect(mistakes(english, { hello: "ß {name}" }, "fr")).toEqual([]);
});

const forms = { "n.one": "one", "n.other": "other" };
test.each([
  ["en", ["other", "one", "other", "other", "other"]],
  ["de", ["other", "one", "other", "other", "other"]],
  // French has `many` for a million; a catalogue has no text for it
  ["fr", ["one", "one", "one", "other", "other"]],
] as const)("plurals in %s", (language, expected) => {
  const { tn } = translator(forms, language);
  expect([0, 1, 1.5, 2, 1_000_000].map((count) => tn("n", count))).toEqual(expected);
});

test("a language file has every key and no other", () => {
  const whole: Texts<typeof english> = german;
  // @ts-expect-error a key is missing
  const short: Texts<typeof english> = { hello: "Hallo {name}" };
  // @ts-expect-error a key too many
  const long: Texts<typeof english> = { ...german, hello: "Hallo {name}", bye: "Tschüss" };
  const ofTheApp: keyof Texts<typeof app> = "days.season";
  expect([whole, short, long, ofTheApp]).toHaveLength(4);
});
