import type { RouteObject } from "react-router";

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
      { path: "more", element: <MorePage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];
