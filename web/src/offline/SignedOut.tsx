/** The screens of signing out without a signal: the question, and what there is after it. */
import { useQueryClient } from "@tanstack/react-query";
import { type MouseEvent, useCallback, useEffect, useId, useRef, useState } from "react";

import { navigation, session } from "../api/client";
import { Mark } from "../app/Mark";
import { action, Heading, Page } from "../app/ui";
import { navigation as page } from "../app/worker";
import { useSending } from "../import/send";
import { endSession, isReachable, signOutHere, t, tn } from "./signOut";
import { marked, wipe } from "./wipe";

const other =
  "inline-flex min-h-11 items-center rounded-lg border border-border-strong px-4 font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";

type Step = "checking" | "asking" | "link";

/** In the place of the link "Sign out", from the tap on: follows it if the server answers, else asks here. */
export function AskHere({ href, className }: { href: string; className: string }) {
  const [step, setStep] = useState<Step>("checking");
  const link = useRef<HTMLAnchorElement>(null);

  useEffect(() => {
    if (step === "link") return link.current?.focus();
    if (step !== "checking") return undefined;
    let gone = false;
    void isReachable().then((reachable) => {
      if (gone) return;
      if (reachable) navigation.assign(href);
      setStep(reachable ? "link" : "asking");
    });
    return () => void (gone = true);
  }, [step, href]);

  if (step === "asking") return <Question stay={() => setStep("link")} />;
  if (step === "checking") return <output className={className}>{t("app.loading")}</output>;
  const again = (event: MouseEvent) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    setStep("checking");
  };
  return (
    <a ref={link} className={className} href={href} onClick={again}>
      {t("more.signOut")}
    </a>
  );
}

function Question({ stay }: { stay: () => void }) {
  const client = useQueryClient();
  const id = useId();
  const safe = useRef<HTMLButtonElement>(null);
  const [impossible, setImpossible] = useState(false);
  const unsent = useSending().items.filter(({ step, file }) => step !== "sent" && file !== null).length;
  // The safe answer
  useEffect(() => safe.current?.focus(), []);

  return (
    <div className="p-4">
      <div id={id} className="pb-3">
        <p>{t("signOut.question")}</p>
        {unsent > 0 && <p className="pt-2 font-semibold">{tn("signOut.unsent", unsent)}</p>}
      </div>
      <div className="flex flex-wrap gap-3">
        <button ref={safe} type="button" className={action} aria-describedby={id} onClick={stay}>
          {t("signOut.stay")}
        </button>
        <button type="button" className={other} onClick={() => (signOutHere(client) ? session.left() : setImpossible(true))}>
          {t("more.signOut")}
        </button>
      </div>
      <p role="alert" className={impossible ? "pt-3" : ""}>
        {impossible && t("signOut.impossible")}
      </p>
    </div>
  );
}

/** All there is after signing out without a signal. It ends the session as soon as the server can be reached. */
export function SignedOut() {
  const [step, setStep] = useState<"first" | "failed" | "again">("first");
  const last = useRef(0);

  const end = useCallback(async () => {
    const number = ++last.current;
    const ended = await endSession();
    if (!ended && number === last.current) setStep("failed");
  }, []);
  const again = useCallback(() => {
    setStep("again");
    void end();
  }, [end]);

  useEffect(() => {
    // Once more, in case it was cut off
    void wipe();
    // The theme went with it; the server's page has the user's own
    const root = document.documentElement;
    if ("stored" in root.dataset) root.classList.toggle("dark", matchMedia("(prefers-color-scheme: dark)").matches);
    void end();
  }, [end]);

  useEffect(() => {
    const shown = () => document.visibilityState === "visible" && again();
    // Another tab has ended it
    const changed = () => marked() || page.reload();
    window.addEventListener("online", again);
    document.addEventListener("visibilitychange", shown);
    window.addEventListener("storage", changed);
    return () => {
      window.removeEventListener("online", again);
      document.removeEventListener("visibilitychange", shown);
      window.removeEventListener("storage", changed);
    };
  }, [again]);

  return (
    <Page>
      <div className="flex flex-col items-center pt-12 text-center">
        <Mark alt="" />
        <Heading title={t("signedOut.title")} className="pt-4 text-2xl font-bold">
          {t("signedOut.title")}
        </Heading>
        <p className="pt-2 text-text-secondary">{t("signedOut.text")}</p>
        <output className="block pt-6 pb-2 text-text-muted">
          {step === "failed" && t("signedOut.noAnswer")}
          {step === "again" && t("app.loading")}
        </output>
        {/* Stays while it is tried again, and keeps the focus */}
        {step !== "first" && (
          <button type="button" className={action} onClick={again}>
            {t("app.retry")}
          </button>
        )}
      </div>
    </Page>
  );
}
