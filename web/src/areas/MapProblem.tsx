import { link } from "../app/ui";
import { noteUrl, placeOf, wayUrl, type Way } from "../map/osm";
import { t } from "../messages";

/** A link to openstreetmap.org, in a new tab, and saying so to screen readers. */
function External({ href, text }: { href: string; text: string }) {
  return (
    <a className={link} href={href} target="_blank" rel="noopener noreferrer">
      {text} <span className="sr-only">{t("osm.newTab")}</span>
    </a>
  );
}

/** What is to report: a line of these ways, or something missing at this point. */
export type Props = { ways: Way[] } | { at: number[] };

/**
 * Where to report what is wrong or missing on the map: a note there, and for a line also its way, if OpenStreetMap has
 * one.
 */
export default function MapProblem(props: Props) {
  const line = "ways" in props;
  const { way, at, parts } = line ? placeOf(props.ways) : { way: null, at: props.at, parts: 1 };
  return (
    <div className="pb-3">
      <p>
        <strong className="font-semibold text-text-primary">{t(line ? "osm.wrong" : "osm.missing")}</strong> {t("osm.why")}
      </p>
      <p className="flex flex-col items-start sm:flex-row sm:flex-wrap sm:gap-x-6">
        {way ? <External href={wayUrl(way)} text={t("osm.see")} /> : null}
        <External href={noteUrl(at, line ? 17 : 14)} text={t("osm.note")} />
      </p>
      {way && parts > 1 ? <p>{t("osm.longest", { count: parts })}</p> : null}
    </div>
  );
}
