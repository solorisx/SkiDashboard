import { queryOptions, useQuery } from "@tanstack/react-query";
import { useParams } from "react-router";

import { reloadOnceAnswered } from "../api/client";
import { NotFoundPage } from "../app/NotFoundPage";
import { Failed, Heading, Loading, Page } from "../app/ui";
import { t } from "../messages";

// The screen is fetched when it is first shown, not with the app
const screen = queryOptions({
  queryKey: ["screen", "fix"],
  queryFn: () => import("./FixPage"),
  staleTime: Infinity,
  gcTime: Infinity,
  structuralSharing: false,
  retry: false,
});

export function FixRoute() {
  const { id = "" } = useParams();
  return /^\d{1,15}$/.test(id) ? <Loaded key={id} id={Number(id)} /> : <NotFoundPage />;
}

function Loaded({ id }: { id: number }) {
  const loaded = useQuery(screen);
  if (loaded.data) return <loaded.data.FixPage id={id} />;
  // Another import first; if the browser keeps its failure, a reload
  const retry = async () => {
    if (!(await loaded.refetch()).data) await reloadOnceAnswered();
  };
  const title = t("day.correct");
  return (
    <Page>
      <Heading title={title} className="text-2xl font-bold">
        {title}
      </Heading>
      {loaded.isError ? <Failed error={loaded.error} retry={() => void retry()} /> : <Loading />}
    </Page>
  );
}
