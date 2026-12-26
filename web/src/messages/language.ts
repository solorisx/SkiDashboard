export const LANGUAGES = ["en", "de", "fr"] as const;
export type Language = (typeof LANGUAGES)[number];

/** Fixed before any text is read: some are read as their module loads. */
export const LANGUAGE: Language = "en";
