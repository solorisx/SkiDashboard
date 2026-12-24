import { queryOptions, useQuery } from "@tanstack/react-query";

import { reloadOnceAnswered } from "../api/client";
import { Failed, Heading, Loading, Page } from "../app/ui";
import { t } from "../messages";

// The screen is fetched when it is first shown, not with the app
const screen = queryOptions({
  queryKey: ["screen", "import"],
  queryFn: () => import("./ImportPage"),
  staleTime: Infinity,
  gcTime: Infinity,
  structuralSharing: false,
  retry: false,
});

export function ImportRoute() {
  const loaded = useQuery(screen);
  if (loaded.data) {
    const { ImportPage } = loaded.data;
    return <ImportPage />;
  }
  // Another import first; if the browser keeps its failure, a reload
  const retry = async () => {
    if (!(await loaded.refetch()).data) await reloadOnceAnswered();
  };
  return (
    <Page>
      <Heading title={t("more.import")} className="text-2xl font-bold">
        {t("more.import")}
      </Heading>
      {loaded.isError ? <Failed error={loaded.error} retry={() => void retry()} /> : <Loading />}
    </Page>
  );
}
