/** The page's side of the service worker (core/templates/pwa/app-sw.js): registering, updates and a new version. */
import { LANGUAGE } from "../messages/language";
import { followedTheme } from "./theme";

const HOUR = 3_600_000;
const THEME = "slopelog-theme";
/** The worker holds one language. English keeps the address it always had. */
const WORKER = LANGUAGE === "en" ? "/app/sw.js" : `/app/sw.js?lang=${LANGUAGE}`;

/** The worker of another build than this page's, waiting for "Reload". */
let ready: ServiceWorker | null = null;
let closed = false;
const listeners = new Set<() => void>();

function offer(worker: ServiceWorker | null) {
  ready = worker;
  listeners.forEach((listener) => listener());
}

export const newVersion = {
  subscribe(listener: () => void) {
    listeners.add(listener);
    return () => void listeners.delete(listener);
  },
  shown: () => ready !== null && !closed,
  /** Gone until the next start. */
  close() {
    closed = true;
    offer(ready);
  },
  /** Only ever on the user's tap: nothing else reloads the page. */
  reload() {
    const worker = ready!;
    // Once a tap: a screen may hold the reload with the browser's own question (files being sent)
    let go = () => {
      go = () => {};
      navigation.reload();
    };
    // Another tab may have let it take over already
    if (worker.state === "activated") return go();
    worker.addEventListener("statechange", () => worker.state === "activated" && go());
    // oxlint-disable-next-line unicorn/require-post-message-target-origin -- to a worker, not a window
    worker.postMessage({ type: "activate" });
    // With a signal the reload brings the new version anyway
    setTimeout(() => go(), 4000);
  },
};

export const navigation = { reload: () => window.location.reload() };

/** Asks a new worker whether it has this page's build: if so it takes over without a word. */
function ask(worker: ServiceWorker) {
  const entry = document.querySelector("script[src]")?.getAttribute("src");
  const channel = new MessageChannel();
  // The worker that removes itself answers nothing
  channel.port1.addEventListener("message", ({ data }: MessageEvent<{ mine: boolean }>) => {
    offer(data.mine ? null : worker);
    channel.port1.close();
  });
  channel.port1.start();
  worker.postMessage({ entry }, [channel.port2]);
}

/** Once its files are stored; a failed install is left to the next check. */
function watch(worker: ServiceWorker) {
  if (worker.state !== "installing") return ask(worker);
  const installed = () => {
    if (worker.state === "installing") return;
    worker.removeEventListener("statechange", installed);
    if (worker.state !== "redundant") ask(worker);
  };
  worker.addEventListener("statechange", installed);
}

async function register() {
  // Some browsers that refuse workers answer with nothing
  const registration: ServiceWorkerRegistration | undefined = await navigator.serviceWorker.register(WORKER, {
    scope: "/app/",
  });
  if (!registration) return;
  const next = registration.installing ?? registration.waiting;
  if (next) watch(next);
  registration.addEventListener("updatefound", () => registration.installing && watch(registration.installing));
  let checked = Date.now();
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible" || Date.now() - checked < HOUR) return;
    checked = Date.now();
    // Offline: the next time
    registration.update().catch(() => {});
  });
}

const start = () => void register().catch(() => {});

/** In a production build only, and after the page has loaded so that it doesn't slow the start. */
export function startWorker(production = import.meta.env.PROD): void {
  if (!production || !("serviceWorker" in navigator)) return;
  if (document.readyState === "complete") start();
  else window.addEventListener("load", start, { once: true });
}

/** The server puts the theme into its page, but the worker's built-in page, marked `data-stored`, has none. */
export function rememberTheme(theme: string): void {
  try {
    localStorage.setItem(THEME, theme);
  } catch {
    // No storage: the built-in page starts light
  }
}

export function applyStoredTheme(): void {
  const root = document.documentElement;
  if (!("stored" in root.dataset)) return;
  try {
    if ((followedTheme() ?? localStorage.getItem(THEME)) === "dark") root.classList.add("dark");
  } catch {
    // As above
  }
}
