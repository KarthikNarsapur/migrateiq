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
let wiping = false;

function systemQuery(): MediaQueryList | null {
  return typeof window.matchMedia === "function" ? window.matchMedia(DARK_QUERY) : null;
}

function systemTheme(): Theme {
  return systemQuery()?.matches === true ? "dark" : "light";
}

/**
 * Runs the change while the new theme grows as a circle out of `button`. Changes at once without
 * browser support, with reduced motion, or while a wipe runs: Chromium crashes the tab when a second
 * transition replaces one with a live script animation.
 */
function wipe(button: Element, change: () => void): void {
  const still = typeof window.matchMedia === "function" && window.matchMedia(REDUCED_MOTION_QUERY).matches;
  if (still || wiping || typeof document.startViewTransition !== "function") {
    change();
    return;
  }
  const box = button.getBoundingClientRect();
  const x = box.left + box.width / 2;
  const y = box.top + box.height / 2;
  const radius = Math.hypot(Math.max(x, window.innerWidth - x), Math.max(y, window.innerHeight - y));
  // The browser photographs the page after the callback, so React has to render inside it.
  const transition = document.startViewTransition(() => flushSync(change));
  wiping = true;
  const done = (): void => {
    wiping = false;
  };
  transition.finished.then(done, done);
  transition.ready.then(
    () =>
      // A script animation, because the CSP forbids the inline style that would pass x and y to CSS.
      document.documentElement.animate(
        { clipPath: [`circle(0 at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`] },
        { duration: 400, easing: "ease-in-out", pseudoElement: "::view-transition-new(root)" },
      ),
    () => undefined, // The browser skipped the wipe; the theme still changes.
  );
}

export function useTheme(): [Theme, (button: Element) => void] {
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

  const toggle = (button: Element): void =>
    wipe(button, () =>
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
