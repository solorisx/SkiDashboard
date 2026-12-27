/** Addresses on openstreetmap.org for reporting what is wrong or missing. They carry a place of the map, nothing else. */

const OSM = "https://www.openstreetmap.org";

export type Way = { geometry: { coordinates: number[][] }; properties: { osm_way?: number | null } };

export const wayUrl = (way: number) => `${OSM}/way/${way}`;

/** The way in OpenStreetMap's editor. */
export const editUrl = (way: number) => `${OSM}/edit?way=${way}`;

/** A new note with its marker at `[lon, lat]`. */
export const noteUrl = ([lon, lat]: number[], zoom: number) => `${OSM}/note/new#map=${zoom}/${lat!.toFixed(5)}/${lon!.toFixed(5)}`;

/**
 * A line's length in degrees of latitude, good enough to compare the parts of one area; `point` is where `rest` of
 * that length is left, on the line.
 */
function walk(line: number[][], rest = Infinity) {
  let length = 0;
  let point = line[0]!;
  let [lon, lat] = point;
  for (const [x, y] of line) {
    const step = Math.hypot((x! - lon!) * Math.cos((y! * Math.PI) / 180), y! - lat!);
    if (step && length < rest && length + step >= rest) {
      const share = (rest - length) / step;
      point = [lon! + (x! - lon!) * share, lat! + (y! - lat!) * share];
    }
    length += step;
    [lon, lat] = [x, y];
  }
  return { length, point };
}

/**
 * Where to report a problem with a lift or piste of these parts: the longest way OpenStreetMap has, and the middle of
 * it. A document from before the way ids has none.
 */
export function placeOf(parts: Way[]) {
  // A part with a way goes before any without: no line is 1000 degrees long
  const rank = ({ geometry, properties }: Way) => walk(geometry.coordinates).length + (properties.osm_way ? 1000 : 0);
  const { geometry, properties } = parts.toSorted((a, b) => rank(b) - rank(a))[0]!;
  const line = geometry.coordinates;
  return { way: properties.osm_way, at: walk(line, walk(line).length / 2).point };
}
