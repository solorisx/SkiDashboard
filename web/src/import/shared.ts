/**
 * The files another app shared with Slopelog, as the worker (core/templates/pwa/app-sw.js) left them on the device.
 * Nothing here sends anything.
 */
import { SHARED } from "../offline/wipe";

const KEPT_MS = 24 * 3_600_000;

/** `unknown`: shared while the device didn't know who was there, so it may be somebody else's. */
export type Shared = { key: string; file: File; unknown: boolean };

/** An app may share a file under a name without an ending, which the import goes by. */
async function named(blob: Blob, name: string) {
  if (/\.[a-z][a-z0-9]{0,4}$/i.test(name)) return name;
  const start = new TextDecoder("latin1").decode(await blob.slice(0, 1024).arrayBuffer());
  if (start.slice(8, 12) === ".FIT") return `${name}.fit`;
  return start.includes("<gpx") ? `${name}.gpx` : name;
}

/**
 * What waits for user `id`. What another user shared, or what has waited a day, is deleted unseen. A file shared while
 * nobody was known belongs to the first user who is here for it, and to nobody after them; that it was so stays noted.
 * With `another`, somebody else was signed in just before: such a file is deleted too.
 */
export async function waiting(id: number, another = false): Promise<Shared[]> {
  if (!(await caches.has(SHARED))) return [];
  const cache = await caches.open(SHARED);
  const found: (Shared & { at: number })[] = [];
  for (const request of await cache.keys()) {
    const answer = await cache.match(request);
    if (!answer) continue;
    const owner = answer.headers.get("X-Owner");
    const at = Number(answer.headers.get("X-Time"));
    if ((owner ? owner !== `${id}` : another) || !(Date.now() - at < KEPT_MS)) {
      await cache.delete(request);
      continue;
    }
    if (!owner) {
      const headers = new Headers(answer.headers);
      headers.set("X-Owner", `${id}`);
      headers.set("X-Unknown", "1");
      await cache.put(request, new Response(await answer.clone().blob(), { headers }));
    }
    const blob = await answer.blob();
    const name = await named(blob, decodeURIComponent(answer.headers.get("X-Name") ?? ""));
    // Its own time for each: two files of one name and size are two files
    found.push({ key: request.url, at, unknown: !owner || answer.headers.has("X-Unknown"), file: new File([blob], name, { lastModified: at + found.length }) });
  }
  return found.toSorted((a, b) => a.at - b.at).map(({ key, file, unknown }) => ({ key, file, unknown }));
}

export async function discard(key: string): Promise<void> {
  if (await caches.has(SHARED)) await (await caches.open(SHARED)).delete(key);
}
