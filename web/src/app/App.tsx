import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect } from "react";
import { Outlet, ScrollRestoration } from "react-router";

import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { t } from "../messages";
import { Mark } from "./Mark";
import { Nav } from "./Nav";
import { NewVersion } from "./NewVersion";
import { action, Heading, Loading, message } from "./ui";
import { rememberTheme } from "./worker";

/** Loads the user once, applies the theme, then shows the screen. */
export function App() {
  const me = useQuery(meQuery);
  const theme = me.data?.theme;

  useEffect(() => {
    // The shell view already set the class; this follows a later change
    if (!theme) return;
    document.documentElement.classList.toggle("dark", theme === "dark");
    rememberTheme(theme);
  }, [theme]);

  if (me.data) {
    return (
      <>
        <ScrollRestoration />
        <Frame>
          <Outlet />
        </Frame>
      </>
    );
  }
  const status = me.error instanceof ApiError ? me.error.status : 0;
  // With the room of the rail already, so that the text doesn't move when the navigation arrives
  if (me.isPending || status === 401) {
    return (
      <div className="min-[992px]:pl-24">
        <Loading />
      </div>
    );
  }
  if (status === 404) {
    return (
      <main className="p-4">
        <Heading title={t("app.unavailable")} className={message}>
          {t("app.unavailable")}
        </Heading>
        <a className={action} href="/home/">
          {t("app.oldApp")}
        </a>
      </main>
    );
  }
  // With the navigation: without a signal the app has started and says so, it isn't a dead page
  return (
    <Frame>
      <main className="p-4" role="alert">
        {/* From 992 px the mark is in the rail */}
        <div className="pb-3 min-[992px]:hidden">
          <Mark alt="" />
        </div>
        <Heading title={t("app.error")} className={message}>
          {t("app.error")}
        </Heading>
        <button type="button" className={action} onClick={() => void me.refetch()}>
          {t("app.retry")}
        </button>
      </main>
    </Frame>
  );
}

/** The navigation and room for it, a bar or a rail; below the screen the card for a new version. */
function Frame({ children }: { children: ReactNode }) {
  return (
    <>
      <Nav />
      <div className="flex min-h-dvh flex-col pb-[calc(4rem+env(safe-area-inset-bottom))] min-[992px]:pb-0 min-[992px]:pl-24">
        <div>{children}</div>
        <NewVersion />
      </div>
    </>
  );
}
