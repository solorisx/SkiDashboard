import { t } from "../messages/install";

/** The three steps on an iPhone, which has no question of its own to ask. */
export function Steps({ id }: { id: string }) {
  return (
    <ol id={id} className="list-decimal space-y-2 pl-5">
      <li>
        <span className="flex items-center gap-2">
          {t("install.share")}
          <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 shrink-0 fill-none stroke-current stroke-2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M12 15V3m-4 4 4-4 4 4M7 11H5v10h14V11h-2" />
          </svg>
        </span>
        <span className="block text-sm text-text-muted">{t("install.shareNote")}</span>
      </li>
      <li>{t("install.add")}</li>
      <li>{t("install.open")}</li>
    </ol>
  );
}
