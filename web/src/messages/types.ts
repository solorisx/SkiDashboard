/** What a language file must hold: a text for every key of the English one, and no other key. */
export type Texts<English> = Record<keyof English, string>;
