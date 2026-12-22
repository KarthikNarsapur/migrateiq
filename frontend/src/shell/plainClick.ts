import type { MouseEvent } from "react";

/** False for new-tab and new-window clicks, which are left to the browser. */
export function isPlainClick(event: MouseEvent): boolean {
  return event.button === 0 && !(event.metaKey || event.ctrlKey || event.shiftKey || event.altKey);
}
