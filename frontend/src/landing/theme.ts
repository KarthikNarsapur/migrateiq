/**
 * Light / dark theme for the landing page.
 *
 * The default follows the visitor's `prefers-color-scheme` and keeps following it until they use
 * the toggle. Their choice is kept in module memory for the life of the tab only: web storage is
 * reserved for the OAuth redirect (eslint.config.js, tests/sourceRules.test.ts), so the choice is
 * not persisted across reloads.
 */

import { useEffect, useState } from "react";
import { flushSync } from "react-dom";

export type Theme = "light" | "dark";

const DARK_QUERY = "(prefers-color-scheme: dark)";
const REDUCED_MOTION_QUERY = "(prefers-reduced-motion: reduce)";
let chosen: Theme | null = null;

function systemQuery(): MediaQueryList | null {
  return typeof window.matchMedia === "function" ? window.matchMedia(DARK_QUERY) : null;
}

function systemTheme(): Theme {
  return systemQuery()?.matches === true ? "dark" : "light";
}

/** Runs the change behind a wipe (landing.css), or at once without browser support or with reduced motion. */
function wipe(change: () => void): void {
  const still = typeof window.matchMedia === "function" && window.matchMedia(REDUCED_MOTION_QUERY).matches;
  if (still || typeof document.startViewTransition !== "function") {
    change();
    return;
  }
  // The browser photographs the page after the callback, so React has to render inside it.
  // `ready` rejects when a second click skips the running wipe; the theme still changes.
  document.startViewTransition(() => flushSync(change)).ready.catch(() => undefined);
}

export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() => chosen ?? systemTheme());

  useEffect(() => {
    const query = systemQuery();
    if (query === null) return undefined;
    const onChange = (): void => {
      if (chosen === null) setTheme(query.matches ? "dark" : "light");
    };
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);

  const toggle = (): void =>
    wipe(() =>
      setTheme((current) => {
        const next: Theme = current === "dark" ? "light" : "dark";
        chosen = next;
        return next;
      }),
    );
  return [theme, toggle];
}

/** For tests: forget the in-memory choice. */
export function resetThemeChoice(): void {
  chosen = null;
}
