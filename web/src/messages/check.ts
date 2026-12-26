import type { Language } from "./language";

type Catalogue = Record<string, string>;

const names = (text: string) => (text.match(/\{\w+\}/g) ?? []).toSorted().join(" ");

/** What is wrong with a language's catalogue beside the English one of the same name. Run by the tests only. */
export function mistakes(english: Catalogue, other: Catalogue, language: Language): string[] {
  return Object.entries(other).flatMap(([key, text]) => {
    const found: string[] = [];
    if (!text.trim()) found.push(`${key}: empty`);
    else if (names(text) !== names(english[key] ?? "")) found.push(`${key}: other {names} than in English`);
    if (key.endsWith(".one") && !(`${key.slice(0, -4)}.other` in other)) found.push(`${key}: no .other`);
    if (language === "de" && text.includes("ß")) found.push(`${key}: has ß`);
    return found;
  });
}
