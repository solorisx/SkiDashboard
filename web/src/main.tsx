import "./styles.css";

import { QueryClientProvider } from "@tanstack/react-query";
import { type ReactNode, StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router";

import { navigation, session } from "./api/client";
import { errorReporting } from "./app/errorReport";
import { loadEarly } from "./app/onDemand";
import { createQueryClient } from "./app/queryClient";
import { routes } from "./app/routes";
import { healWidth } from "./app/width";
import { applyStoredTheme, startWorker } from "./app/worker";
import { startInstall } from "./install/prompt";
import { marked, signedOut } from "./offline/wipe";

const root = document.getElementById("root");
if (!root) throw new Error("#root is missing");

applyStoredTheme();
// Not waited for: the first render goes on meanwhile
void healWidth();
startWorker();
startInstall();

const client = createQueryClient();
const screen = createRoot(root, errorReporting());
const show = (content: ReactNode) =>
  screen.render(
    <StrictMode>
      <QueryClientProvider client={client}>{content}</QueryClientProvider>
    </StrictMode>,
  );

/** After signing out without a signal: instead of the app. If this doesn't load, a page of the server does the rest. */
session.left = () =>
  void signedOut().then(
    ({ SignedOut }) => show(<SignedOut />),
    // Not "/": that leads a signed-in user back into the client
    () => navigation.assign("/coverage/"),
  );

if (marked()) {
  session.left();
} else {
  // Before the first render: the part of this address needn't wait for `/me`
  loadEarly(client, routes);
  // The slash: the link to the days stays inside the scope of the worker
  show(<RouterProvider router={createBrowserRouter(routes, { basename: "/app/" })} />);
}
