import { type MouseEvent, useId } from "react";

import type { FixRun } from "../api/rides";
import type { schemeOf } from "../lines/signs";
import { t } from "../messages/fix";
import { PistePicker, PisteText, type ShownPiste } from "./PistePicker";
import { type FormError, RideForm } from "./RideForm";

export type ChosenPiste = ShownPiste & { piste_ids: number[] };

/** The piste of one ride to add or to swap, in the card of its run. No time: it starts with the run. */
export function PisteForm({
  dayId,
  run,
  scheme,
  piste,
  choose,
  gone,
  ...rest
}: {
  dayId: number;
  run: FixRun;
  scheme: ReturnType<typeof schemeOf>;
  piste: ChosenPiste | null;
  choose: (piste: ChosenPiste) => void;
  error: FormError | null;
  busy: boolean;
  save: () => void;
  cancel: () => void;
  gone: () => void;
  stray: (event: MouseEvent) => boolean;
}) {
  const id = useId();
  return (
    <RideForm
      title={t("fix.whichPiste")}
      changeLabel={t("fix.changePiste")}
      chosen={piste && <PisteText piste={piste} scheme={scheme} />}
      renderPicker={(focus, done) => (
        <PistePicker
          dayId={dayId}
          runId={run.id}
          scheme={scheme}
          start={run.start}
          focus={focus}
          gone={gone}
          choose={(found) => {
            choose(found);
            done();
          }}
        />
      )}
      errorId={`${id}-wrong`}
      {...rest}
    />
  );
}
