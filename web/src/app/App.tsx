import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { Outlet } from "react-router";

import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { t } from "../messages";

const action = "inline-flex min-h-11 items-center rounded-lg bg-btn-primary-bg px-4 font-semibold text-on-primary";

/** Loads the user once, applies the theme, then shows the screen. */
export function App() {
  const me = useQuery(meQuery);
  const theme = me.data?.theme;

  useEffect(() => {
    // The shell view already set the class; this follows a later change
    if (theme) document.documentElement.classList.toggle("dark", theme === "dark");
  }, [theme]);

  if (me.data) return <Outlet />;
  const status = me.error instanceof ApiError ? me.error.status : 0;
  if (me.isPending || status === 401) return <output>{t("app.loading")}</output>;
  if (status === 404) {
    return (
      <main className="p-4">
        <p>{t("app.unavailable")}</p>
        <a className={action} href="/home/">
          {t("app.oldApp")}
        </a>
      </main>
    );
  }
  return (
    <main className="p-4" role="alert">
      <p>{t("app.error")}</p>
      <button type="button" className={action} onClick={() => void me.refetch()}>
        {t("app.retry")}
      </button>
    </main>
  );
}
