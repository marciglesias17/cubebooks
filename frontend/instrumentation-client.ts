// Runs in the browser before the app hydrates.

import { noteRouterTransitionStart } from "@/lib/use-url-filters";

// The router reports every navigation it starts. The URL filters hook needs
// to know, so it does not write the old page's filters into the address bar
// while the next page is on its way (see lib/use-url-filters).
export function onRouterTransitionStart(url: string) {
  noteRouterTransitionStart(url);
}
