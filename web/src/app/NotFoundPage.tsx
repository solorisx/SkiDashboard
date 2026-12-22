import { Link } from "react-router";

import { t } from "../messages";
import { link } from "./ui";

export function NotFoundPage() {
  return (
    <main className="p-4">
      <p>{t("app.notFound")}</p>
      <Link className={link} to="/">
        {t("app.home")}
      </Link>
    </main>
  );
}
