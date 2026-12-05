// Modifier-aware navigation helper.
//
// Browsers open links in a new tab on cmd/ctrl-click (and a new window on
// shift-click), but plain onClick + router.push() swallows those modifiers.
// `navigate` restores the expected behavior for click-to-navigate elements
// (table rows, cards, ...) that are not real anchors.

import type { MouseEvent } from "react";

type RouterLike = {
  push: (href: string) => void;
};

/**
 * Navigate to `href` honoring click modifiers: cmd/ctrl/shift-click and
 * middle-click open a new tab/window via `window.open`, a plain left click
 * performs a client-side `router.push`.
 */
export function navigate(e: MouseEvent, href: string, router: RouterLike): void {
  if (e.metaKey || e.ctrlKey || e.shiftKey || e.button === 1) {
    window.open(href, "_blank");
  } else {
    router.push(href);
  }
}
