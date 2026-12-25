import { expect, test, vi } from "vitest";

test("signed out on the device, and the part that says so doesn't load: a page of the server, not the start", async () => {
  vi.doMock("./offline/wipe", async (original) => ({
    ...(await original<typeof import("./offline/wipe")>()),
    marked: () => true,
    signedOut: () => Promise.reject(new TypeError("Failed to fetch")),
  }));
  const { navigation } = await import("./api/client");
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  document.body.appendChild(Object.assign(document.createElement("div"), { id: "root" }));

  await import("./main");

  // "/" would lead a signed-in user back into the client, which would come here again, without end
  await vi.waitFor(() => expect(assign.mock.calls).toEqual([["/coverage/"]]));
});
