import "./styles.css";

import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router";

import { errorReporting } from "./app/errorReport";
import { loadEarly } from "./app/onDemand";
import { createQueryClient } from "./app/queryClient";
import { routes } from "./app/routes";
import { applyStoredTheme, startWorker } from "./app/worker";
import { startInstall } from "./install/prompt";

const root = document.getElementById("root");
if (!root) throw new Error("#root is missing");

applyStoredTheme();
startWorker();
startInstall();

const client = createQueryClient();
// Before the first render: the part of this address needn't wait for `/me`
loadEarly(client, routes);

// The slash: the link to the days stays inside the scope of the worker
createRoot(root, errorReporting()).render(
  <StrictMode>
    <QueryClientProvider client={client}>
      <RouterProvider router={createBrowserRouter(routes, { basename: "/app/" })} />
    </QueryClientProvider>
  </StrictMode>,
);
