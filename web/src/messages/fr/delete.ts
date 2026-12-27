import type { remove as english } from "../en/delete";
import type { Texts } from "../types";

export const remove: Texts<typeof english> = {
  "delete.picture": "Enregistrer comme image",
  "delete.pictureOffline": "Vous êtes hors ligne. L’image a besoin de réseau.",
  "delete.open": "Supprimer cette journée",
  "delete.title": "Supprimer la journée du {date} ?",
  "delete.text": "Ses remontées et ses pistes ne compteront plus.",
  "delete.polar": "Elle reste chez Polar et ne sera plus importée. Tout fichier que vous avez ajouté pour elle est aussi supprimé. Pour la récupérer, restaurez-la sous Réglages, Journées supprimées. Le nom que vous lui avez donné et les trajets que vous avez corrigés ne reviennent pas.",
  "delete.strava":
    "Elle reste sur Strava et ne sera plus importée. Tout fichier que vous avez ajouté pour elle est aussi supprimé. Pour la récupérer, restaurez-la sous Réglages, Journées supprimées, et ajoutez à nouveau ce fichier. Le nom que vous lui avez donné et les trajets que vous avez corrigés ne reviennent pas.",
  "delete.file":
    "Tout fichier que vous avez ajouté pour elle est aussi supprimé. Pour la récupérer, ajoutez à nouveau le fichier ; s’il est refusé, restaurez d’abord la journée sous Réglages, Journées supprimées. Le nom que vous lui avez donné et les trajets que vous avez corrigés ne reviennent pas.",
  "delete.yes": "Supprimer la journée",
  "delete.no": "La garder",
  "delete.deleting": "Suppression…",
  "delete.failed": "Suppression impossible. Réessayez.",
  "delete.busy": "Vos journées sont en cours de mise à jour. Réessayez dans un instant.",
};
