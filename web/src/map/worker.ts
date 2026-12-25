/**
 * The address the map library starts its own worker from. The browser doesn't ask the app's worker for that file, as it
 * lies outside `/app/`: without a signal there would be no map. The page does get it, and starts it from a `blob:` address.
 */
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";

let file: Blob | null = null;
let address = "";
let maps = 0;

/** Before a map is drawn. Without the app's worker, or if this fails, the file's own address is used. */
export async function loadWorker(): Promise<void> {
  if (file || !navigator.serviceWorker?.controller) return;
  try {
    const response = await fetch(workerUrl);
    if (response.ok) file = new Blob([await response.text()], { type: "text/javascript" });
  } catch {
    // As without the app's worker
  }
}

/** For one more map. */
export function takeAddress(): string {
  maps++;
  if (!address && file) address = URL.createObjectURL(file);
  return address || workerUrl;
}

/** The library ends its workers with the last map. */
export function freeAddress(): void {
  if (--maps || !address) return;
  URL.revokeObjectURL(address);
  address = "";
}
