import { queryOptions, useQuery } from "@tanstack/react-query";

import { reloadOnceAnswered } from "../api/client";
import { Failed, Heading, Loading, Page } from "../app/ui";
import { t } from "../messages";

// Fetched when it is first shown, not with the app
const screen = queryOptions({
  queryKey: ["screen", "settings"],
  queryFn: () => import("./SettingsPage"),
  staleTime: Infinity,
  gcTime: Infinity,
  structuralSharing: false,
  retry: false,
});

export function SettingsRoute() {
  const loaded = useQuery(screen);
  if (loaded.data) return <loaded.data.SettingsPage />;
  // Another import first; if the browser keeps its failure, a reload
  const retry = async () => {
    if (!(await loaded.refetch()).data) await reloadOnceAnswered();
  };
  return (
    <Page>
      <Heading title={t("more.settings")} className="text-2xl font-bold">
        {t("more.settings")}
      </Heading>
      {loaded.isError ? <Failed error={loaded.error} retry={() => void retry()} /> : <Loading />}
    </Page>
  );
}
