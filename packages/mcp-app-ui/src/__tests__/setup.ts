import "@testing-library/jest-dom/vitest";

// Minimal ResizeObserver polyfill for Radix UI inside jsdom
if (typeof globalThis.ResizeObserver === "undefined") {
  globalThis.ResizeObserver = class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}
