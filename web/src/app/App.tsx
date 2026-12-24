import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect } from "react";
import { Link, Outlet, ScrollRestoration, useLocation } from "react-router";

import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { t } from "../messages";
import { Mark } from "./Mark";
import { Nav } from "./Nav";
import { NewVersion } from "./NewVersion";
import { action, Heading, link, Loading, message } from "./ui";
import { rememberTheme } from "./worker";

/** Loads the user once, applies the theme, then shows the screen. */
export function App() {
  const me = useQuery(meQuery);
  const theme = me.data?.theme;
  const { pathname } = useLocation();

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
          {/* The link below is at the window's bottom on a short page */}
          <div className="flex-1">
            <Outlet />
          </div>
          {!/^\/feedback\/?$/.test(pathname) && (
            <p className="px-4 pb-2 text-center">
              <Link to="/feedback" state={{ from: pathname }} className={`${link} text-sm`} style={{ color: "var(--sl-text-muted)" }}>
                {t("feedback.link")}
              </Link>
            </p>
          )}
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
        {children}
        <NewVersion />
      </div>
    </>
  );
}
