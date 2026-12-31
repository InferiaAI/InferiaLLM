import "@testing-library/jest-dom/vitest";

// Node's built-in Web Storage may shadow JSDOM with an empty placeholder.
// Keep the tests on the per-window storage implementation in every Node release.
const jsdomWindow = (globalThis as unknown as { jsdom?: { window: Window } })
  .jsdom?.window;
if (jsdomWindow) {
  for (const name of ["localStorage", "sessionStorage"] as const) {
    if (typeof jsdomWindow[name]?.clear === "function" && window !== jsdomWindow) {
      Object.defineProperty(window, name, {
        configurable: true,
        value: jsdomWindow[name],
      });
    }
  }
}

// jsdom does not implement scrollIntoView — stub it so chat auto-scroll is a
// no-op in tests rather than throwing.
if (typeof Element.prototype.scrollIntoView !== "function") {
  Element.prototype.scrollIntoView = function scrollIntoView() {};
}
