import type { ReactNode } from "react";

/** The one look of "new", in yellow; yellow says nothing else. */
export function NewChip({ children }: { children: ReactNode }) {
  return <b className="inline-block rounded-sm bg-new px-1.5 py-0.5 text-xs leading-tight font-bold text-on-new">{children}</b>;
}
