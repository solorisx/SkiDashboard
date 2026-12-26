import type { Language } from "./language";

type Catalogue = Record<string, string>;

/** Only English puts an article before a place; see the badge names of places. */
const MAY_BE_EMPTY = new Set(["badges.the"]);

const names = (text: string) => (text.match(/\{\w+\}/g) ?? []).toSorted().join(" ");

/** What is wrong with a language's catalogue beside the English one of the same name. Run by the tests only. */
export function mistakes(english: Catalogue, other: Catalogue, language: Language): string[] {
  return Object.entries(other).flatMap(([key, text]) => {
    const found: string[] = [];
    if (!text && MAY_BE_EMPTY.has(key)) return found;
    if (!text.trim()) found.push(`${key}: empty`);
    else if (names(text) !== names(english[key] ?? "")) found.push(`${key}: other {names} than in English`);
    if (key.endsWith(".one") && !(`${key.slice(0, -4)}.other` in other)) found.push(`${key}: no .other`);
    if (language === "de" && text.includes("ß")) found.push(`${key}: has ß`);
    if (language !== "en" && /["“”„]/.test(text)) found.push(`${key}: quotes other than « »`);
    return found;
  });
}
