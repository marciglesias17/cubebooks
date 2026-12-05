"use client";

import { useState } from "react";

/**
 * Calls `seed` (which sets the form state) during the render in which a dialog
 * opens, or in which one of `deps` changes while it is open, so a reopened
 * dialog never shows the previous entity's values and there is no frame with
 * stale fields. This is the "adjust state while rendering" pattern from
 * react.dev/learn/you-might-not-need-an-effect, kept in one place.
 *
 * `seed` must only call state setters of the calling component.
 */
export function useSeedOnOpen(open: boolean, deps: readonly unknown[], seed: () => void) {
  const [prev, setPrev] = useState<{ open: boolean; deps: readonly unknown[] | null }>({
    open: false,
    deps: null,
  });
  const depsChanged =
    prev.deps === null ||
    prev.deps.length !== deps.length ||
    deps.some((dep, i) => !Object.is(dep, prev.deps![i]));
  if (prev.open !== open || (open && depsChanged)) {
    setPrev({ open, deps });
    if (open) seed();
  }
}
