/**
 * From 1100 px the Day and area pages show the map beside the text: the map stays, the text scrolls. The order in the
 * code, and so for the keyboard, is the same on every width: link one level up, map, text. Only while there is a map
 * (`.hero`); without one the page is one column. The classes are here and not in a page, so that one screen doesn't
 * load the other's part. `styles.css` names this file as a source, has the variant `side` (from 1100 px), and what concerns
 * the page around these two: the two columns of a `main` with a map and its link one level up.
 */

/** Around the map: as high as the window, less the line above the page where there is one (`styles.css`). */
export const mapPane =
  "relative side:sticky side:top-0 side:h-[calc(100dvh-var(--sl-above,0px))] side:self-start side:[grid-area:1/1]";

/** For the map itself: it fills its pane. */
export const paneMap = "side:mb-0 side:h-full";

/** The text: a sheet over the foot of the map, and beside it from 1100 px. */
export const textPane =
  "relative min-w-0 rounded-t-2xl bg-bg-page px-4 pb-12 side:rounded-t-none side:px-6 side:pb-16 side:[grid-area:1/2]";

/** Takes the sides of `textPane` back, for what stays at the top of it. */
export const textBleed = "-mx-4 px-4 side:-mx-6 side:px-6";
