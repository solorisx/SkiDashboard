import type { Plugin } from "postcss";

/**
 * What of the map library the app never shows, by what would bring it: the class names of its style rules. The library
 * draws every icon into its stylesheet, which the app's worker stores on each device. `mapStyles.test.ts` fails when
 * the code starts to use one of them: then take its line out.
 */
export const UNUSED = {
  Popup: ["popup"],
  GeolocateControl: ["ctrl-geolocate", "user-location"],
  GlobeControl: ["ctrl-globe"],
  TerrainControl: ["ctrl-terrain"],
  FullscreenControl: ["ctrl-fullscreen", "ctrl-shrink", "pseudo-fullscreen"],
  ScaleControl: ["ctrl-scale"],
  // Options: `maplibreLogo` (off unless asked for) and the compass of `NavigationControl` (we turn it off)
  maplibreLogo: ["ctrl-logo"],
  showCompass: ["ctrl-compass"],
};

const DROPPED = new RegExp(`maplibregl-(${Object.values(UNUSED).flat().join("|")})`);

/** Takes those rules out of the library's stylesheet; no other file is touched. */
export const dropUnusedMapStyles: Plugin = {
  postcssPlugin: "drop-unused-map-styles",
  Once(root) {
    if (!root.source?.input.file?.endsWith("maplibre-gl.css")) return;
    root.walkAtRules("keyframes", (animation) => {
      if (DROPPED.test(animation.params)) animation.remove();
    });
    root.walkRules((rule) => {
      const kept = rule.selectors.filter((selector) => !DROPPED.test(selector));
      if (!kept.length) rule.remove();
      else if (kept.length < rule.selectors.length) rule.selectors = kept;
    });
  },
};
