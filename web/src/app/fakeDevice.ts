import { vi } from "vitest";

/** `matchMedia` of a device whose theme the test switches. */
export function fakeDevice(dark: boolean) {
  const listeners = new Set<() => void>();
  const device = {
    listeners,
    set(next: boolean) {
      dark = next;
      listeners.forEach((listener) => listener());
    },
  };
  vi.stubGlobal("matchMedia", () => ({
    get matches() {
      return dark;
    },
    addEventListener: (_: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
  }));
  return device;
}
