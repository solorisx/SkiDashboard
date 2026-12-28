import { createHash } from "node:crypto";

import { describe, expect, test } from "vitest";

import { t, translator } from ".";
import { mistakes } from "./check";
import { app } from "./en/app";
import { LANGUAGES, type Language } from "./language";
import type { Texts } from "./types";

type Catalogue = Record<string, string>;
const TRANSLATED = ["de", "fr"] as const satisfies Language[];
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

const namesOf = (language: string) =>
  Object.keys(files).flatMap((name) => (name.startsWith(`${language}/`) ? [name.slice(language.length + 1)] : []));
/** All texts of a language, by key. */
const textsOf = (language: string): Catalogue =>
  Object.assign({}, ...Object.entries(files).flatMap(([name, texts]) => (name.startsWith(`${language}/`) ? [texts] : [])));

/**
 * The texts that are the same as in English, each on purpose: names, units and words that are the same in both. Texts
 * without a word of their own ("{from} – {until}") needn't be here.
 */
const SAME: Record<(typeof TRANSLATED)[number], string[]> = {
  de: [
    // Names
    "app.name", "app.title", "strava.title", "polar.title",
    "help.garmin", "help.apple", "help.polar", "help.suunto", "help.coros", "help.strava",
    // Units
    "fix.metres", "fix.kilometres", "recap.metres", "stat.kilometres", "trip.metres",
    // Words that are the same in German
    "areas.order.name", "bulk.ski", "bulk.snowboard", "day.pisteNumber", "feedback.browser", "group.freeride",
    "more.admin", "more.version", "offline.offline", "rarity.bronze", "rarity.gold", "settings.mails",
  ],
  fr: [
    // By file, in the order of the file
    "app.name",
    "app.title",
    "badges.title",
    "most.pistes",
    "inTotal.pistes.one",
    "inTotal.pistes.other",
    "difficulty.freeride",
    "count.pistes.one",
    "count.pistes.other",
    "stat.kilometres",
    "day.pisteNumber",
    "area.kind.pistes",
    "group.freeride",
    "rarity.bronze",
    "strava.title",
    "polar.title",
    "badges.licence",
    "feedback.page",
    "fix.metres",
    "fix.kilometres",
    "help.garmin",
    "help.apple",
    "help.polar",
    "help.suunto",
    "help.coros",
    "help.strava",
    "bulk.ski",
    "bulk.snowboard",
    "recap.metres",
    "recap.pistes.one",
    "recap.pistes.other",
    "trip.metres",
    "more.version",
  ],
};

// A language counts from its first file on, so one can be missing here
describe.each(TRANSLATED.filter((language) => Object.keys(textsOf(language)).length > 0))("in %s", (language) => {
  const own = textsOf(language);
  const fromEnglish = Object.entries(textsOf("en"));

  test("every catalogue has its file", () => {
    expect(namesOf(language)).toEqual(namesOf("en"));
  });

  test("only the texts listed here are the same as in English", () => {
    const same = fromEnglish.filter(([key, text]) => own[key] === text && /\p{L}/u.test(text.replace(/\{\w+\}/g, "")));
    expect(same.map(([key]) => key).toSorted()).toEqual(SAME[language].toSorted());
  });

  test("the words of the season stand in the totals as they are", () => {
    expect(own["totals.of.this"]).toContain(own["when.thisSeason"]);
    expect(own["totals.of.season"]).toContain(own["when.season"]);
  });

  // source.json holds a fingerprint of each English text as it was translated. This fails when an English text is new or
  // was changed: look at its translation, then (docs/dev-guide.md)
  // npx vitest run --config vite.config.ts src/messages -t "in de > source" -u
  test("source.json: every translation is of today's English text", async () => {
    const now = fromEnglish.map(([key, text]) => [key, createHash("sha256").update(text).digest("hex").slice(0, 8)]);
    await expect(`${JSON.stringify(Object.fromEntries(now), null, 2)}\n`).toMatchFileSnapshot(`${language}/source.json`);
  });
});

test("French has a narrow space that doesn't break before ; : ! ? % and inside « », and a round apostrophe", () => {
  const wrong = Object.entries(textsOf("fr")).filter(([, text]) => /[^\u202f][;:!?%»]|«(?!\u202f)|'/.test(text));
  expect(wrong).toEqual([]);
});

const english = { hello: "Hello {name}", "day.one": "{count} day", "day.other": "{count} days" };
const german = { hello: "Hallo {name}", "day.one": "{count} Tag", "day.other": "{count} Tage" };

test.each([
  ["another name", { hello: "Hallo {nom}" }, "hello: other {names} than in English"],
  ["a name too few", { hello: "Hallo" }, "hello: other {names} than in English"],
  ["no .other", { "day.one": "{count} Tag" }, "day.one: no .other"],
  ["ß", { hello: "Grüße {name}" }, "hello: has ß"],
  ["other quotes", { hello: "„{name}“" }, "hello: quotes other than « »"],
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
