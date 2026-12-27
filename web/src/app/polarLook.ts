/** Opening the app asks for new days at Polar; the server decides whether it looks. Loaded only with a connection. */
import { lookAtPolar } from "../api/polar";

const APART_MS = 30 * 60_000;
let sent: number | undefined;

function opened() {
  if (document.visibilityState !== "visible" || !navigator.onLine) return;
  if (sent !== undefined && Date.now() - sent < APART_MS) return;
  sent = Date.now();
  void lookAtPolar("opened").catch(() => {});
}

/** Now, and each time the app is shown again. Returns how to stop. */
export function watch() {
  opened();
  document.addEventListener("visibilitychange", opened);
  return () => document.removeEventListener("visibilitychange", opened);
}
