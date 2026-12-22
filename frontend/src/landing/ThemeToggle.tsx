import { MoonIcon, SunIcon } from "./icons";
import type { Theme } from "./theme";

export function ThemeToggle({
  theme,
  onToggle,
  className = "lp-btn lp-btn-icon",
}: {
  readonly theme: Theme;
  readonly onToggle: (button: Element) => void;
  readonly className?: string;
}) {
  const dark = theme === "dark";
  return (
    <button
      type="button"
      className={className}
      aria-label="Dark mode"
      aria-pressed={dark}
      onClick={(event) => onToggle(event.currentTarget)}
    >
      {dark ? <SunIcon /> : <MoonIcon />}
    </button>
  );
}
