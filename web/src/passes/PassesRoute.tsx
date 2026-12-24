import { queryOptions, useQuery } from "@tanstack/react-query";

import { navigation } from "../api/client";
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

const TITLES = { PassesPage: "passes.title", PassPage: "pass.title", TicketDaysPage: "without.title" } as const;

export function PassesRoute({ screen = "PassesPage" }: { screen?: keyof typeof TITLES }) {
  const loaded = useQuery(screens);
  if (loaded.data) {
    const Screen = loaded.data[screen];
    return <Screen />;
  }
  /**
   * Another import first. A browser may keep its failure, and after a deploy the file has another name, so then a
   * reload: only while the server answers, as offline it would leave the app for the browser's error page.
   */
  const retry = async () => {
    if ((await loaded.refetch()).data) return;
    const answered = await fetch(window.location.href, { method: "HEAD", cache: "no-store" }).then(
      (response) => response.ok,
      () => false,
    );
    if (answered) navigation.assign(window.location.href);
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
