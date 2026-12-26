import type { trips as english } from "../en/trips";
import type { Texts } from "../types";

export const trips: Texts<typeof english> = {
  "trips.intro": "Des journées de ski séparées par un jour de pause au plus.",
  "trips.only": "Séjours {count}",
  "trips.all": "Avec les jours isolés {count}",
  "trips.days.one": "jour",
  "trips.days.other": "jours",
  "trips.empty": "Pas encore de séjour",
  "trips.emptyText":
    "Deux journées de ski séparées par un jour de pause au plus forment ici un séjour, automatiquement.",
  "trip.heading": "Séjour",
  "trip.notFound": "Ce séjour n’existe pas.",
  "trip.skiDays": "Journées de ski",
  "trip.best": "Record, le {date}",
  "trip.metres": "{metres} m",
  "trip.days": "Jours",
  "trip.rename": "Renommer le séjour",
  "trip.name": "Nom du séjour",
  "trip.save": "Enregistrer",
  "trip.saving": "Enregistrement…",
  "trip.cancel": "Annuler",
  "trip.automatic": "Utiliser le nom automatique",
  "trip.automaticName": "« {name} »",
  "trip.saved": "Nom enregistré",
  "trip.empty": "Entrez un nom.",
  "trip.tooLong": "Utilisez au plus {count} caractères.",
  "trip.refused": "Ce nom ne peut pas être utilisé. Modifiez-le et réessayez.",
  "trip.offline": "Le nom n’a pas été enregistré. Vérifiez votre connexion et réessayez.",
  "trip.failed": "Le nom n’a pas pu être enregistré. Réessayez.",
};
