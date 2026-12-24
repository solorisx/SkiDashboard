import type { RouteObject } from "react-router";

import { AreaPage } from "../areas/AreaPage";
import { LinePage } from "../areas/LinePage";
import { AreasPage } from "../areas/AreasPage";
import { DayPage } from "../days/DayPage";
import { DaysPage } from "../days/DaysPage";
import { FeedbackRoute } from "../feedback/FeedbackRoute";
import { FixRoute } from "../fix/FixRoute";
import { ImportRoute } from "../import/ImportRoute";
import { NextPage } from "../next/NextPage";
import { PassesRoute } from "../passes/PassesRoute";
import { SettingsRoute } from "../settings/SettingsRoute";
import { App } from "./App";
import { MorePage } from "./MorePage";
import { NotFoundPage } from "./NotFoundPage";

export const routes: RouteObject[] = [
  {
    element: <App />,
    children: [
      { index: true, element: <DaysPage /> },
      { path: "days/:id", element: <DayPage /> },
      { path: "days/:id/fix", element: <FixRoute /> },
      { path: "areas", element: <AreasPage /> },
      { path: "areas/:id", element: <AreaPage /> },
      { path: "areas/:id/lifts/:line", element: <LinePage kind="lift" /> },
      { path: "areas/:id/pistes/:line", element: <LinePage kind="piste" /> },
      { path: "next", element: <NextPage /> },
      { path: "passes", element: <PassesRoute /> },
      { path: "passes/without", element: <PassesRoute screen="TicketDaysPage" /> },
      { path: "passes/new", element: <PassesRoute screen="NewPassPage" /> },
      { path: "passes/:id", element: <PassesRoute screen="PassPage" /> },
      { path: "passes/:id/edit", element: <PassesRoute screen="EditPassPage" /> },
      { path: "import", element: <ImportRoute /> },
      { path: "more", element: <MorePage /> },
      { path: "feedback", element: <FeedbackRoute /> },
      { path: "settings", element: <SettingsRoute /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];
