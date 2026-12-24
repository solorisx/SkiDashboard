import { queryOptions, useQuery } from "@tanstack/react-query";

import { reloadOnceAnswered } from "../api/client";
import { Failed, Heading, Loading, Page } from "../app/ui";
import { t } from "../messages";

// The screens are fetched when one is first shown, not with the app
const screens = queryOptions({
  queryKey: ["screen", "passes"],
  queryFn: () => import("./screens"),
  staleTime: Infinity,
  gcTime: Infinity,
  structuralSharing: false,
  retry: false,
});

const TITLES = {
  PassesPage: "passes.title",
  PassPage: "pass.title",
  TicketDaysPage: "without.title",
  NewPassPage: "pass.add",
  EditPassPage: "pass.edit",
} as const;

export function PassesRoute({ screen = "PassesPage" }: { screen?: keyof typeof TITLES }) {
  const loaded = useQuery(screens);
  if (loaded.data) {
    const Screen = loaded.data[screen];
    return <Screen />;
  }
  // Another import first; if the browser keeps its failure, a reload
  const retry = async () => {
    if (!(await loaded.refetch()).data) await reloadOnceAnswered();
  };
  const title = t(TITLES[screen]);
  return (
    <Page>
      <Heading title={title} className="text-2xl font-bold">
        {title}
      </Heading>
      {loaded.isError ? <Failed error={loaded.error} retry={() => void retry()} /> : <Loading />}
    </Page>
  );
}
