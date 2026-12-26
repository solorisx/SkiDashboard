import type { feedback as english } from "../en/feedback";
import type { Texts } from "../types";

export const feedback: Texts<typeof english> = {
  "feedback.intro": "Es geht an die Person, die Slopelog entwickelt.",
  "feedback.label": "Was ist passiert, oder was wünschst du dir?",
  "feedback.hint": "Eine fehlende Bahn, eine falsche Zahl, eine Seite, die du nicht verstanden hast",
  "feedback.count": "{count} von 4\u202f000 Zeichen",
  "feedback.with": "Das wird mitgeschickt: deine Benutzernummer, deine E-Mail-Adresse, diese Seite, die Version der App und dein Browser.",
  "feedback.account": "Benutzernummer",
  "feedback.page": "Seite",
  "feedback.noPage": "Nicht zu einer bestimmten Seite",
  "feedback.browser": "Browser",
  "feedback.send": "Senden",
  "feedback.sending": "Wird gesendet…",
  "feedback.empty": "Schreib zuerst etwas.",
  "feedback.long": "Zu lang zum Senden. Kürze es auf 4\u202f000 Zeichen.",
  "feedback.unclear": "Wir wissen nicht, ob es gesendet wurde: Es kam keine klare Antwort zurück.",
  "feedback.tooMany": "Nicht gesendet: Das sind vorerst genug Nachrichten. Versuch es später nochmals.",
  "feedback.mailFailed": "Nicht gesendet: Die Mail ging nicht raus. Versuch es in einer Weile nochmals.",
  "feedback.failed": "Nicht gesendet: Etwas ist schiefgelaufen.",
  "feedback.other": "Dein Text ist noch hier. Du kannst auch schreiben an",
  "feedback.sent": "Gesendet. Danke.",
  "feedback.back": "Zurück zur Seite",
  "feedback.again": "Noch etwas schreiben",
};
