import { en } from "./en";

type Params = Record<string, string | number>;
type PluralId<Table> = { [K in keyof Table]: K extends `${infer Base}.other` ? Base : never }[keyof Table];

const plurals = new Intl.PluralRules("en");

function fill(text: string, params: Params): string {
  return text.replace(/\{(\w+)\}/g, (match, name: string) => String(params[name] ?? match));
}

/** `t` and `tn` over a catalogue. */
export function translator<Table extends Record<string, string>>(catalogue: Table) {
  const texts: Record<string, string> = catalogue;
  return {
    t: (id: keyof Table & string, params: Params = {}): string => fill(texts[id] ?? id, params),
    /** `count` picks the form; pass a formatted number as another parameter if it can reach 1 000. */
    tn: (id: PluralId<Table>, count: number, params: Params = {}): string => {
      const text = texts[`${String(id)}.${plurals.select(count)}`] ?? texts[`${String(id)}.other`] ?? String(id);
      return fill(text, { count, ...params });
    },
  };
}

export const { t, tn } = translator(en);
