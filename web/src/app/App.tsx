import { useQuery, useQueryClient } from "@tanstack/react-query";
import { lazy, type ReactNode, Suspense, useEffect, useLayoutEffect, useRef } from "react";
import { Link, Outlet, ScrollRestoration, useLocation } from "react-router";

import { ApiError, session } from "../api/client";
import { meQuery } from "../api/me";
import { t } from "../messages";
import { useOffline } from "../offline/state";
import { isOther } from "../offline/wipe";
import { Mark } from "./Mark";
import { Nav } from "./Nav";
import { NewVersion } from "./NewVersion";
import { followedTheme, useTheme } from "./theme";
import { action, Heading, link, Loading, message } from "./ui";
import { remember } from "./up";
import { navigation, rememberTheme } from "./worker";

const hide = () => void (document.documentElement.style.visibility = "hidden");

/**
 * Shows nothing until the page has started again and asked who is signed in. How many files weren't sent is noted for
 * the user's next sign-in, unless they `left`.
 */
function restart(left: boolean) {
  hide();
  // Files still to be sent would hold the reload with a question
  session.ended();
  navigation.reload();
  // After the reload is on its way, as it throws where the browser refuses storage
  if (left) sessionStorage.clear();
}

session.other = () => restart(true);
// Without a key, the server had everything deleted: signed out. Else the session may have ended in another tab
window.addEventListener("storage", ({ key }) => isOther() && restart(key === null));
// The browser may keep the page as it is, and bring it back with "Back"
window.addEventListener("pagehide", hide);
window.addEventListener("pageshow", ({ persisted }) => persisted && restart(isOther()));

/** Loads the user once, applies the theme, then shows the screen. */
export function App() {
  const me = useQuery(meQuery);
  const theme = useTheme();
  const client = useQueryClient();
  // A marked device tells the account what it shows, at the start and when it switches; not sent, the next start does
  useEffect(() => {
    if (theme && followedTheme()) void import("./sendTheme").then((sender) => sender.tell(client)).catch(() => {});
  }, [theme, client]);
  const season = me.data?.current_season;
  useEffect(() => void (season && import("../offline/ahead").then((ahead) => ahead.start(season)).catch(() => {})), [season]);
  const unset = me.data?.time_zone === "UTC";
  useEffect(() => void (unset && import("./detectZone").then((zone) => zone.detect(client)).catch(() => {})), [unset, client]);
  const polar = me.data?.polar === "connected";
  useEffect(() => {
    if (!polar) return;
    const watching = import("./polarLook").then((look) => look.watch());
    watching.catch(() => {});
    return () => void watching.then((stop) => stop(), () => {});
  }, [polar]);
  const location = useLocation();
  const { pathname } = location;
  const { down } = useOffline();
  // For the link one level up: what the history holds. Each entry, also one with the same path
  useLayoutEffect(() => remember(location.pathname), [location]);

  // Somebody else has signed in, and the screens still have what they loaded before: gone before the next paint
  const id = me.data?.id;
  const before = useRef(id);
  useLayoutEffect(() => {
    if (before.current && id && before.current !== id) restart(true);
    before.current = id;
  }, [id]);

  // Before the paint: the first screen has the right theme
  useLayoutEffect(() => {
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
          {/* One paragraph for both: beside a map it has its place under the text (styles.css) */}
          {(me.data.polar_days || !/^\/feedback\/?$/.test(pathname)) && (
            <p className="px-4 pb-2 text-center">
              {me.data.polar_days && (
                <span data-credit className="block pb-2 text-sm text-text-muted">
                  {t("app.polarCredit")}
                </span>
              )}
              {!/^\/feedback\/?$/.test(pathname) && (
                <Link to="/feedback" state={{ from: pathname }} className={`${link} text-sm`} style={{ color: "var(--sl-text-muted)" }}>
                  {t("feedback.link")}
                </Link>
              )}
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
        <Suspense>{down === "waiting" && <OfflineLine />}</Suspense>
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
  // Neither the server nor the device has an answer (offline/store.ts): as after an update whose build has nothing yet
  const code = me.error instanceof ApiError && me.error.status === 0 ? me.error.code : "";
  const text = code === "offline" ? t("app.offline") : t(code ? "app.unreachable" : "app.error");
  // With the navigation: without a signal the app has started and says so, it isn't a dead page
  return (
    <Frame>
      <main className="p-4" role="alert">
        {/* From 992 px the mark is in the rail */}
        <div className="pb-3 min-[992px]:hidden">
          <Mark alt="" />
        </div>
        <Heading title={text} className={message}>
          {text}
        </Heading>
        <button type="button" className={action} onClick={() => void me.refetch()}>
          {t("app.retry")}
        </button>
      </main>
    </Frame>
  );
}

// Without the line the page still shows
const OfflineLine = lazy(() => import("../offline/OfflineLine").catch(() => ({ default: (): ReactNode => null })));

/** The navigation and room for it, a bar or a rail; above the screen the line without a signal, below the screen the card for a new version. */
function Frame({ children }: { children: ReactNode }) {
  const { down, oldest } = useOffline();
  const { pathname } = useLocation();
  return (
    <>
      <Nav />
      <div className="flex min-h-dvh flex-col pb-[calc(4rem+env(safe-area-inset-bottom))] min-[992px]:pb-0 min-[992px]:pl-24">
        <Suspense>{(down || oldest[pathname]) && <OfflineLine />}</Suspense>
        {children}
        <NewVersion />
      </div>
    </>
  );
}
