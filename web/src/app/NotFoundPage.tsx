import { Link } from "react-router";

import { t } from "../messages";

export function NotFoundPage() {
  return (
    <main className="p-4">
      <p>{t("app.notFound")}</p>
      <Link className="text-link underline" to="/">
        {t("app.home")}
      </Link>
    </main>
  );
}
