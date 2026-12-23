import type { RouteObject } from "react-router";

import { AreaPage } from "../areas/AreaPage";
import { AreasPage } from "../areas/AreasPage";
import { DayPage } from "../days/DayPage";
import { DaysPage } from "../days/DaysPage";
import { App } from "./App";
import { MorePage } from "./MorePage";
import { NotFoundPage } from "./NotFoundPage";

export const routes: RouteObject[] = [
  {
    element: <App />,
    children: [
      { index: true, element: <DaysPage /> },
      { path: "days/:id", element: <DayPage /> },
      { path: "areas", element: <AreasPage /> },
      { path: "areas/:id", element: <AreaPage /> },
      { path: "more", element: <MorePage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];
