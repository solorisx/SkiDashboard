import { type ReactNode, useEffect, useRef, useState } from "react";

import { secondary } from "../app/ui";
import { quiet } from "../fix/styles";
import { formatNumber } from "../format";
import { t } from "../messages/whyNot";

/** Rows drawn at once, and with each "Show more". */
export const PAGE = 10;

/** A list to choose one row of. The chosen one is in it however far down it stands, so that it always shows. */
export function Rows<T>({ items, keyOf, chosen, choose, render }: {
  items: T[];
  keyOf: (item: T) => number;
  chosen: (item: T) => boolean;
  choose: (item: T) => void;
  render: (item: T) => ReactNode;
}) {
  const [limit, setLimit] = useState(PAGE);
  const list = useRef<HTMLUListElement>(null);
  // The first of the new rows takes the focus once it is drawn: the button stands behind them, or is gone
  const next = useRef<number | null>(null);
  useEffect(() => {
    if (next.current === null) return;
    list.current?.querySelectorAll<HTMLElement>("button")[next.current]?.focus();
    next.current = null;
  });
  const rest = items.length - limit;
  return (
    <>
      <ul ref={list} className="divide-y divide-border border-b border-border">
        {items
          .filter((item, index) => index < limit || chosen(item))
          .map((item) => (
            <li key={keyOf(item)}>
              <button
                type="button"
                aria-current={chosen(item) || undefined}
                onClick={() => choose(item)}
                className={`${quiet} w-full flex-wrap gap-x-3 px-2 py-2.5 text-left aria-[current=true]:bg-bg-subtle`}
              >
                {render(item)}
              </button>
            </li>
          ))}
      </ul>
      {rest > 0 && (
        <button
          type="button"
          className={`${secondary} mt-2 w-full justify-center`}
          onClick={() => {
            next.current = limit;
            setLimit(limit + PAGE);
          }}
        >
          {t("fix.showMore", { count: formatNumber(Math.min(PAGE, rest)) })}
        </button>
      )}
    </>
  );
}

/** What stands in a row: the text, and the share at the end. */
export function RowText({ name, facts, share, children }: { name: string; facts: string[]; share: string; children?: ReactNode }) {
  return (
    <>
      {children}
      <span className="min-w-0 flex-[1_1_9rem]">
        <span className="block leading-snug font-semibold">{name}</span>
        <span className="block text-sm text-text-muted first-letter:uppercase">{facts.filter(Boolean).join(" · ")}</span>
      </span>
      {share && <span className="ml-auto font-bold whitespace-nowrap tabular-nums">{share}</span>}
    </>
  );
}
