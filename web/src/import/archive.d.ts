// Types of archive.js, the copy of static/js/utils/activity-archive.js

export declare const LIMITS: Readonly<{ fileBytes: number; skiFiles: number; entries: number }>;

export declare class ArchiveError extends Error {
  constructor(code: string);
  readonly code: string;
  readonly needsExtractedFiles: boolean;
}

export type Entry = { name: string; size: number; loose?: boolean; read: () => Promise<Uint8Array<ArrayBuffer>> };

export type SkiFile = {
  name: string;
  stravaId: string | null;
  title: string;
  sportType: string;
  read: Entry["read"];
};

export type Plan = {
  ski: SkiFile[];
  otherTypes: Record<string, number>;
  unsupported: Record<string, number>;
  noFile: number;
  unknownTypes: { label: string; count: number }[];
};

export declare function openZip(file: File): Promise<Entry[]>;
export declare function openFiles(files: Iterable<File> | ArrayLike<File>): Promise<Entry[]>;
export declare function plan(entries: Entry[], options?: { labels?: Record<string, string> }): Promise<Plan>;
