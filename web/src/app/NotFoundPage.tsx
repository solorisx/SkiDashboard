import { Link } from "react-router";

import { t } from "../messages";
import { Heading, link, message } from "./ui";

export function NotFoundPage() {
  return (
    <main className="p-4">
      <Heading title={t("app.notFound")} className={message}>
        {t("app.notFound")}
      </Heading>
      <Link className={link} to="/">
        {t("app.home")}
      </Link>
    </main>
  );
}
