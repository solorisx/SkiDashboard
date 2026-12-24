import { queryOptions, useQuery } from "@tanstack/react-query";

import { reloadOnceAnswered } from "../api/client";
import { Failed, Heading, Loading, Page } from "../app/ui";
import { t } from "../messages";

// Fetched when it is first shown, not with the app
const screen = queryOptions({
  queryKey: ["screen", "feedback"],
  queryFn: () => import("./FeedbackPage"),
  staleTime: Infinity,
  gcTime: Infinity,
  structuralSharing: false,
  retry: false,
});

export function FeedbackRoute() {
  const loaded = useQuery(screen);
  if (loaded.data) return <loaded.data.FeedbackPage />;
  // Another import first; if the browser keeps its failure, a reload
  const retry = async () => {
    if (!(await loaded.refetch()).data) await reloadOnceAnswered();
  };
  return (
    <Page>
      <Heading title={t("feedback.title")} className="text-2xl font-bold">
        {t("feedback.title")}
      </Heading>
      {loaded.isError ? <Failed error={loaded.error} retry={() => void retry()} /> : <Loading />}
    </Page>
  );
}
