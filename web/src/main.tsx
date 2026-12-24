import "./styles.css";

import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router";

import { errorReporting } from "./app/errorReport";
import { loadEarly } from "./app/onDemand";
import { createQueryClient } from "./app/queryClient";
import { routes } from "./app/routes";

const root = document.getElementById("root");
if (!root) throw new Error("#root is missing");

const client = createQueryClient();
// Before the first render: the part of this address needn't wait for `/me`
loadEarly(client, routes);

createRoot(root, errorReporting()).render(
  <StrictMode>
    <QueryClientProvider client={client}>
      <RouterProvider router={createBrowserRouter(routes, { basename: "/app" })} />
    </QueryClientProvider>
  </StrictMode>,
);
