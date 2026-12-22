import { useSyncExternalStore } from "react";

/** Below this width the sidebar is a drawer. Keep in step with the media queries in shell.css. */
const COMPACT_QUERY = "(max-width: 59.99rem)";

function query(): MediaQueryList | null {
  return typeof window.matchMedia === "function" ? window.matchMedia(COMPACT_QUERY) : null;
}

function subscribe(listener: () => void): () => void {
  const list = query();
  list?.addEventListener("change", listener);
  return () => list?.removeEventListener("change", listener);
}

export function useCompact(): boolean {
  return useSyncExternalStore(subscribe, () => query()?.matches === true);
}
