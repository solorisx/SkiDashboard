import type { feedback as english } from "../en/feedback";
import type { Texts } from "../types";

export const feedback: Texts<typeof english> = {
  "feedback.intro": "Votre message arrive chez la personne qui développe Slopelog.",
  "feedback.label": "Que s’est-il passé, ou que souhaitez-vous ?",
  "feedback.hint": "Une remontée qui manque, un chiffre faux, une page peu claire",
  "feedback.count": "{count} caractères sur 4 000",
  "feedback.with":
    "Envoyé avec : votre numéro de compte, votre adresse e-mail, cette page, la version de l’app et votre navigateur.",
  "feedback.account": "Numéro de compte",
  "feedback.page": "Page",
  "feedback.noPage": "Ne concerne pas une page précise",
  "feedback.browser": "Navigateur",
  "feedback.send": "Envoyer",
  "feedback.sending": "Envoi…",
  "feedback.empty": "Écrivez d’abord quelque chose.",
  "feedback.long": "Trop long pour l’envoi. Raccourcissez à 4 000 caractères.",
  "feedback.unclear": "Impossible de savoir si le message est parti : pas de réponse claire.",
  "feedback.tooMany": "Pas envoyé : assez de messages pour l’instant. Réessayez plus tard.",
  "feedback.mailFailed": "Pas envoyé : l’e-mail n’est pas parti. Réessayez dans un moment.",
  "feedback.failed": "Pas envoyé : une erreur s’est produite.",
  "feedback.other": "Votre texte est toujours là. Vous pouvez aussi écrire à",
  "feedback.sent": "Envoyé. Merci.",
  "feedback.back": "Retour à la page",
  "feedback.again": "Écrire un autre message",
};
