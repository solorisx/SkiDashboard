import { en } from "./en";

type Id = keyof typeof en;
type PluralId = { [K in Id]: K extends `${infer Base}.other` ? Base : never }[Id];
type Params = Record<string, string | number>;

const plurals = new Intl.PluralRules("en");

function fill(text: string, params: Params): string {
  return text.replace(/\{(\w+)\}/g, (match, name: string) => String(params[name] ?? match));
}

export function t(id: Id, params: Params = {}): string {
  return fill(en[id], params);
}

/** `count` picks the form; pass a formatted number as another parameter if it can reach 1 000. */
export function tn(id: PluralId, count: number, params: Params = {}): string {
  const table: Record<string, string> = en;
  const text = table[`${id}.${plurals.select(count)}`] ?? table[`${id}.other`] ?? id;
  return fill(text, { count, ...params });
}
