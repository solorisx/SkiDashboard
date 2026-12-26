import type { signOut as english } from "../en/signOut";
import type { Texts } from "../types";

export const signOut: Texts<typeof english> = {
  "signOut.question":
    "Slopelog est injoignable. Se déconnecter sur cet appareil ? Ce qui est enregistré ici sera supprimé, y compris les fichiers pas encore envoyés, dans tous les onglets.",
  "signOut.unsent.one": "{count} fichier n’a pas été envoyé. Il sera perdu.",
  "signOut.unsent.other": "{count} fichiers n’ont pas été envoyés. Ils seront perdus.",
  "signOut.stay": "Rester connecté",
  "signOut.impossible": "Il faut du réseau pour se déconnecter.",
  "signedOut.title": "Vous êtes déconnecté sur cet appareil",
  "signedOut.text":
    "Ce que Slopelog gardait ici est supprimé. Les journées de votre compte sont en sécurité. Votre session prendra fin quand vous rouvrirez Slopelog ici avec du réseau.",
  "signedOut.noAnswer": "Slopelog est injoignable.",
};
