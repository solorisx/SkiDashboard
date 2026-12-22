import { useSuspenseQuery } from "@tanstack/react-query";

import { meQuery } from "../api/me";
import { t } from "../messages";

export function HomePage() {
  const { data: me } = useSuspenseQuery(meQuery);
  return (
    <main className="min-h-dvh bg-bg-page p-4 text-text-primary">
      <h1 className="text-2xl font-bold">{t("home.title")}</h1>
      <p className="text-text-muted">
        {me.display_name ? t("home.signedInAs", { name: me.display_name }) : t("home.signedIn")}
      </p>
    </main>
  );
}
