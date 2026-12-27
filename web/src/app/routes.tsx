import type { RouteObject } from "react-router";

import { CheckRoute } from "../check/CheckRoute";
import { DaysPage } from "../days/DaysPage";
import { FixRoute } from "../fix/FixRoute";
import { t } from "../messages";
import { App } from "./App";
import { MorePage } from "./MorePage";
import { NotFoundPage } from "./NotFoundPage";
import { DayRoute, OnDemand } from "./onDemand";

export const routes: RouteObject[] = [
  {
    element: <App />,
    children: [
      { index: true, element: <DaysPage /> },
      { path: "days/:id", element: <DayRoute part="day" /> },
      { path: "days/:id/fix", element: <FixRoute part="fix" /> },
      { path: "days/:id/pistes", element: <CheckRoute part="check" /> },
      { path: "season", element: <OnDemand part="season" title={t("recap.name")} show={(screen) => <screen.SeasonPage />} /> },
      { path: "areas", element: <OnDemand part="areas" title={t("areas.title")} show={(areas) => <areas.AreasPage />} /> },
      { path: "areas/badges", element: <OnDemand part="areas" title={t("badges.title")} show={(areas) => <areas.BadgesPage />} /> },
      { path: "areas/most-ridden", element: <OnDemand part="areas" title={t("most.title")} show={(areas) => <areas.MostRiddenPage />} /> },
      { path: "areas/:id", element: <OnDemand part="areas" title={t("area.title")} show={(areas) => <areas.AreaPage />} /> },
      { path: "areas/:id/days", element: <OnDemand part="areas" title={t("area.title")} show={(areas) => <areas.AreaDaysPage />} /> },
      { path: "areas/:id/lifts/:line", element: <OnDemand part="areas" title={t("area.title")} show={(areas) => <areas.LinePage kind="lift" />} /> },
      { path: "areas/:id/pistes/:line", element: <OnDemand part="areas" title={t("area.title")} show={(areas) => <areas.LinePage kind="piste" />} /> },
      { path: "next", element: <OnDemand part="next" title={t("next.title")} show={(next) => <next.NextPage />} /> },
      { path: "passes", element: <OnDemand part="passes" title={t("passes.title")} show={(passes) => <passes.PassesPage />} /> },
      { path: "passes/without", element: <OnDemand part="passes" title={t("without.title")} show={(passes) => <passes.TicketDaysPage />} /> },
      { path: "passes/compare", element: <OnDemand part="passes" title={t("passes.title")} show={(passes) => <passes.ComparePage />} /> },
      { path: "passes/next", element: <OnDemand part="passes" title={t("passes.title")} show={(passes) => <passes.NextSeasonPage />} /> },
      { path: "passes/new", element: <OnDemand part="passes" title={t("pass.add")} show={(passes) => <passes.NewPassPage />} /> },
      { path: "passes/:id", element: <OnDemand part="passes" title={t("pass.title")} show={(passes) => <passes.PassPage />} /> },
      { path: "passes/:id/edit", element: <OnDemand part="passes" title={t("pass.edit")} show={(passes) => <passes.EditPassPage />} /> },
      { path: "trips", element: <OnDemand part="trips" title={t("more.trips")} show={(trips) => <trips.TripsPage />} /> },
      { path: "trips/:id", element: <OnDemand part="trips" title={t("more.trips")} show={(trips) => <trips.TripPage />} /> },
      { path: "import", element: <OnDemand part="import" title={t("more.import")} show={(screen) => <screen.ImportPage />} /> },
      { path: "more", element: <MorePage /> },
      { path: "feedback", element: <OnDemand part="feedback" title={t("feedback.title")} show={(screen) => <screen.FeedbackPage />} /> },
      { path: "settings", element: <OnDemand part="settings" title={t("more.settings")} show={(screen) => <screen.SettingsPage />} /> },
      { path: "settings/deleted-days", element: <OnDemand part="settings" title={t("deleted.title")} show={(screen) => <screen.DeletedDaysPage />} /> },
      { path: "settings/strava", element: <OnDemand part="settings" title={t("strava.title")} show={(screen) => <screen.StravaPage />} /> },
      // No title: nothing is said of Polar before the screen knows that it is set up
      { path: "settings/polar", element: <OnDemand part="settings" show={(screen) => <screen.PolarPage />} /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];
