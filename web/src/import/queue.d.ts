// Types of queue.js, the copy of static/js/utils/upload-queue.js
import type { SkiFile } from "./archive.js";

export type Failure = { name: string; result: "rejected" | "notSent"; code: string | null; message: string };

export type Snapshot = {
  state: "idle" | "checking" | "sending" | "waiting" | "paused" | "needs-file" | "stopped" | "done";
  reason: "user" | "sign-in" | "reload" | "switched-off" | "daily-limit" | "storage-full" | null;
  message: string;
  waitUntil: number | null;
  total: number;
  done: number;
  queued: number;
  duplicate: number;
  deleted: number;
  rejected: number;
  notSent: number;
  failures: Failure[];
};

export declare const TIMING: Readonly<Record<string, number>>;

export declare function createUploadQueue(options: {
  files: SkiFile[];
  knownUrl: string;
  fileUrl: string;
  csrfToken: string;
  onChange?: (snapshot: Snapshot) => void;
  fetch?: (url: string, options: RequestInit) => Promise<Response>;
}): {
  start: () => Promise<Snapshot>;
  stop: () => void;
  replaceFiles: (files: SkiFile[]) => boolean;
};
