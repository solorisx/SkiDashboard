import "./styles.css";

import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router";

import { errorReporting } from "./app/errorReport";
import { createQueryClient } from "./app/queryClient";
import { routes } from "./app/routes";

const root = document.getElementById("root");
if (!root) throw new Error("#root is missing");

createRoot(root, errorReporting()).render(
  <StrictMode>
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createBrowserRouter(routes, { basename: "/app" })} />
    </QueryClientProvider>
  </StrictMode>,
);
