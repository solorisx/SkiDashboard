import "./styles.css";

import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router";

import { errorReporting } from "./app/errorReport";
import { createQueryClient } from "./app/queryClient";
import { routes } from "./app/routes";
import { applyStoredTheme, startWorker } from "./app/worker";

const root = document.getElementById("root");
if (!root) throw new Error("#root is missing");

applyStoredTheme();
startWorker();

// The slash: the link to the days stays inside the scope of the worker
createRoot(root, errorReporting()).render(
  <StrictMode>
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createBrowserRouter(routes, { basename: "/app/" })} />
    </QueryClientProvider>
  </StrictMode>,
);
