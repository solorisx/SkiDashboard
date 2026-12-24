import { queryOptions, useQuery } from "@tanstack/react-query";

import { navigation } from "../api/client";
import { Failed, Heading, Loading, Page } from "../app/ui";
import { t } from "../messages";

// The screen is fetched when it is first shown, not with the app
const screen = queryOptions({
  queryKey: ["screen", "passes"],
  queryFn: () => import("./PassesPage"),
  staleTime: Infinity,
  gcTime: Infinity,
  structuralSharing: false,
  retry: false,
});

export function PassesRoute() {
  const loaded = useQuery(screen);
  if (loaded.data) return <loaded.data.PassesPage />;
  return (
    <Page>
      <Heading title={t("passes.title")} className="text-2xl font-bold">
        {t("passes.title")}
      </Heading>
      {loaded.isError ? (
        // A reload, not another import: a browser may keep the failure, and after a deploy the file has another name
        <Failed error={loaded.error} retry={() => navigation.assign(window.location.href)} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}
