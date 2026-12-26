import { type FormEvent, type MouseEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";

import { action, link, secondary } from "../app/ui";
import { t } from "../messages/fix";

export type FormError = { field?: "lift" | "time"; text: string };

/** What both forms share: the title, the chosen line or its picker, the error and the two buttons. */
export function RideForm({
  title,
  changeLabel,
  chosen,
  renderPicker,
  children,
  error,
  errorId,
  busy,
  save,
  cancel,
  stray,
}: {
  title: string;
  changeLabel: string;
  /** What is chosen, null while nothing is. */
  chosen: ReactNode;
  /** `focus`: whether the search field takes it, `done`: to call with a choice. */
  renderPicker: (focus: boolean, done: () => void) => ReactNode;
  children?: ReactNode;
  error: FormError | null;
  errorId: string;
  busy: boolean;
  save: () => void;
  cancel: () => void;
  stray: (event: MouseEvent) => boolean;
}) {
  const id = useId();
  const form = useRef<HTMLFormElement>(null);
  const heading = useRef<HTMLParagraphElement>(null);
  const chosenButton = useRef<HTMLButtonElement>(null);
  const [picking, setPicking] = useState(chosen === null);
  // The picker was opened from the choice, or closed by one: the focus follows
  const [asked, setAsked] = useState(false);
  const shown = picking || chosen === null;

  useEffect(() => {
    // Not in jsdom
    form.current?.scrollIntoView?.({ block: "nearest" });
    heading.current?.focus({ preventScroll: true });
  }, []);

  useEffect(() => {
    if (asked && !shown) chosenButton.current?.focus();
  }, [asked, shown]);

  useEffect(() => {
    const node = form.current;
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") cancel();
    };
    node?.addEventListener("keydown", escape);
    return () => node?.removeEventListener("keydown", escape);
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    // Enter in the search field: there is nothing to save yet
    if (!shown) save();
  };
  const dimmed = busy ? "opacity-60" : "";
  const cancelButton = (
    <button type="button" aria-disabled={busy || undefined} className={`${secondary} scroll-mb-28 ${dimmed}`} onClick={cancel}>
      {t("fix.cancel")}
    </button>
  );
  return (
    <form
      ref={form}
      noValidate
      aria-labelledby={`${id}-title`}
      onSubmit={submit}
      // The form opens under the finger: the second tap of a double tap must not tick, choose or save anything
      onClickCapture={(event) => {
        if (!stray(event)) return;
        event.preventDefault();
        event.stopPropagation();
      }}
      className="scroll-mb-28 border-t border-border bg-bg-subtle px-3 py-3"
    >
      {/* While picking, the list can be long: Cancel stands above it, where the list doesn't move it as it arrives */}
      <div className="flex flex-wrap items-center justify-between gap-x-4 pb-2">
        <p ref={heading} id={`${id}-title`} tabIndex={-1} className="font-bold outline-hidden">
          {title}
        </p>
        {shown && cancelButton}
      </div>
      {!shown && (
        <div className="flex flex-wrap items-center justify-between gap-x-4 rounded-lg border border-border bg-bg-card px-3 py-2">
          {chosen}
          <button
            ref={chosenButton}
            type="button"
            aria-label={changeLabel}
            className={`${link} ml-auto`}
            onClick={() => {
              setAsked(true);
              setPicking(true);
            }}
          >
            {t("fix.change")}
          </button>
        </div>
      )}
      {!shown && children}
      {/* One element in both states, so it is announced once. While picking it stands above the list: below, a long list hides it */}
      <p role="alert" id={errorId} className={`text-sm font-semibold ${error ? (shown ? "pb-2" : "pt-2") : ""}`} style={{ color: "var(--sl-danger-text)" }}>
        {error?.text}
      </p>
      {shown &&
        renderPicker(asked, () => {
          setAsked(true);
          setPicking(false);
        })}
      {!shown && (
        <div className="flex flex-wrap items-center gap-2 pt-3">
          <button type="submit" aria-disabled={busy || undefined} className={`${action} scroll-mb-28 ${dimmed}`}>
            {t(busy ? "fix.saving" : "fix.save")}
          </button>
          {cancelButton}
        </div>
      )}
    </form>
  );
}
