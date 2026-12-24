import { Component, createRef, type ReactNode } from "react";
import { Link } from "react-router";

import { link } from "../app/ui";
import { t } from "../messages/import";

export type Row = {
  key: string;
  name: string;
  state: "waiting" | "sending" | "pending" | "done" | "known" | "problem" | "held";
  text: string;
  /** The day the file leads to. */
  dayId?: number | undefined;
  action?: { label: string; run: (row: HTMLElement) => void };
};

const CLOCK = "M12 7v5l3 2M12 3a9 9 0 100 18 9 9 0 000-18z";
const CHECK = "m5 12.5 4.5 4.5L19 7.5";
const SIGNS: Record<Row["state"], { path: string; colour: string; spins?: boolean }> = {
  waiting: { path: CLOCK, colour: "text-text-muted" },
  sending: { path: "M12 3a9 9 0 109 9", colour: "text-link", spins: true },
  pending: { path: "M12 3a9 9 0 109 9", colour: "text-link", spins: true },
  done: { path: CHECK, colour: "text-success-text" },
  known: { path: CHECK, colour: "text-text-muted" },
  problem: { path: "M12 7v6.5M12 17h.01", colour: "text-danger-text" },
  held: { path: CLOCK, colour: "text-warning-text" },
};

/** Grows less than the text, which needs the room. */
const SIGN_SIZE = { width: "min(2rem, 9vw)", height: "min(2rem, 9vw)" };

export function Sign({ state }: { state: Row["state"] }) {
  const { path, colour, spins } = SIGNS[state];
  return (
    <span data-sign={state} style={SIGN_SIZE} className={`flex shrink-0 items-center justify-center rounded-full bg-bg-subtle ${colour}`}>
      <svg aria-hidden="true" viewBox="0 0 24 24" width="66%" height="66%" className={`fill-none stroke-current stroke-2 ${spins ? "animate-spin motion-reduce:animate-none" : ""}`} strokeLinecap="round" strokeLinejoin="round">
        <path d={path} />
      </svg>
    </span>
  );
}

const open =
  "after:absolute after:inset-0 focus-visible:outline-hidden focus-visible:after:outline-2 focus-visible:after:-outline-offset-2 focus-visible:after:outline-link";

/** The line of a row. One whose button or link gives way to another keeps the focus. */
class Line extends Component<{ state: Row["state"]; children: (row: () => HTMLLIElement) => ReactNode }> {
  private readonly item = createRef<HTMLLIElement>();

  // The only moment that still knows where the focus was before the change
  override getSnapshotBeforeUpdate() {
    return this.item.current!.contains(document.activeElement);
  }

  override componentDidUpdate(_props: unknown, _state: unknown, hadFocus?: boolean) {
    const item = this.item.current!;
    if (hadFocus && !item.contains(document.activeElement)) item.focus({ preventScroll: true });
  }

  override render() {
    return (
      <li
        ref={this.item}
        tabIndex={-1}
        data-row={this.props.state}
        className="relative flex min-h-16 items-center gap-[min(0.75rem,2vw)] border-b border-border px-[min(1rem,4vw)] py-2 outline-hidden last:border-0"
      >
        {this.props.children(() => this.item.current!)}
      </li>
    );
  }
}

function FileRow({ row, element }: { row: Row; element: () => HTMLLIElement }) {
  const name: ReactNode = <span className="block truncate font-semibold">{row.name}</span>;
  return (
    <>
      <Sign state={row.state} />
      {/* The button goes below where large text leaves too little room beside the words */}
      <span className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-x-3">
        <span className="min-w-0 flex-1 basis-40">
          {row.dayId === undefined ? (
            name
          ) : (
            <Link to={`/days/${row.dayId}`} className={open}>
              {name}
            </Link>
          )}
          <span className="block text-sm text-text-muted">{row.text}</span>
        </span>
        {row.action && (
          <button
            type="button"
            aria-label={t("import.named", { action: row.action.label, name: row.name })}
            className={`${link} relative`}
            onClick={() => row.action!.run(element())}
          >
            {row.action.label}
          </button>
        )}
      </span>
      {row.dayId !== undefined && (
        <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 shrink-0 fill-none stroke-current stroke-2 text-link" strokeLinecap="round" strokeLinejoin="round">
          <path d="m9 5 7 7-7 7" />
        </svg>
      )}
    </>
  );
}

export function FileRows({ rows }: { rows: Row[] }) {
  return (
    <ul aria-label={t("import.files")} className="rounded-xl border border-border bg-bg-card">
      {rows.map((row) => (
        <Line key={row.key} state={row.state}>
          {(element) => <FileRow row={row} element={element} />}
        </Line>
      ))}
    </ul>
  );
}
