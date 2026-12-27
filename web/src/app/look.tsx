import type { ReactNode } from "react";
import { useInRouterContext } from "react-router";

import { Group } from "./Nav";

/** The browser's bar takes the colour of what is at the top: a main page's dark band, else the page. */
export function paintBar() {
  const bar = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
  const top = document.querySelector(".sl-band") ?? document.documentElement;
  if (bar) bar.content = getComputedStyle(top).getPropertyValue("--sl-bg-page");
}

/** The browser's bar takes the colour of the band while there is one, and again when it has gone. */
const painted = () => {
  paintBar();
  return () => queueMicrotask(paintBar);
};

/**
 * The top of a main page below 640 px: our dark blue in both themes, with the logo's mountain at the right edge,
 * standing behind what comes next, which overlaps it by 20 px. The words keep clear of the mountain; where they need
 * the room, as with large text, it isn't there. From 640 px both wrappers are gone from the layout.
 * The row of places of a page that has them (`Group`) is its first line; the mountain then stands a little lower, so
 * that it stays clear of the row where the band is short.
 * The logo is addressed: static/brand/ isn't in the client's build stage.
 */
export function Lead({ children }: { children: ReactNode }) {
  const routed = useInRouterContext();
  return (
    <div ref={painted} className="sl-band">
      <div className="sl-back">
        <img src="/static/brand/mark-dark.svg" alt="" className="absolute -right-9 -bottom-[11px] w-29 @max-[19rem]:hidden [.sl-band:has(nav)_&]:-bottom-[19px]" />
      </div>
      {routed && <Group />}
      <div className="@min-[19rem]:max-sm:pr-15 sm:contents">{children}</div>
    </div>
  );
}
