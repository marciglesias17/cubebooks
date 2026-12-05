import { useSyncExternalStore } from "react";

/**
 * Whether a CSS media query matches right now, e.g. "(max-width: 767.98px)" or
 * "(hover: none)". Unlike an effect-based hook it is right on the first client
 * render, so a component that picks one of two layouts with it does not paint
 * the wrong one first. During server rendering and hydration it reports false.
 */
export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (notify) => {
      const list = window.matchMedia(query);
      list.addEventListener("change", notify);
      return () => list.removeEventListener("change", notify);
    },
    () => window.matchMedia(query).matches,
    () => false,
  );
}

/** Below Tailwind's `md`: the phone layout (cards, tab bar, bottom sheets). */
export const BELOW_MD = "(max-width: 767.98px)";

/** Touch-only devices: nothing opens on hover there. */
export const NO_HOVER = "(hover: none)";
