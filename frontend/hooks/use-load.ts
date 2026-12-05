"use client";

import { useCallback, useEffect, useRef, useState } from "react";

/**
 * Runs `fetcher` on mount and again whenever its identity changes (give it a
 * `useCallback` whose deps are the inputs of the request). `loading` is true
 * from the render in which the fetcher changes until the request settles, so
 * there is no frame that shows stale data as if it were current.
 *
 * The fetcher stores its own result and reports its own errors; it must not
 * throw. It receives `isCurrent()`, false once a newer run started or the
 * component unmounted, so a slow stale response can be dropped.
 *
 * `reload` re-runs the same fetcher on demand (after a mutation) with the
 * same loading behaviour.
 */
export function useLoad(fetcher: (isCurrent: () => boolean) => Promise<unknown> | void) {
  const [loading, setLoading] = useState(true);
  // Adjust state while rendering (react.dev "you might not need an effect"):
  // flag loading as soon as the fetcher changes instead of in an effect.
  const [seen, setSeen] = useState({ fetcher });
  if (seen.fetcher !== fetcher) {
    setSeen({ fetcher });
    setLoading(true);
  }

  const runId = useRef(0);
  const start = useCallback(() => {
    const id = ++runId.current;
    const isCurrent = () => id === runId.current;
    const promise = Promise.resolve(fetcher(isCurrent)).finally(() => {
      if (isCurrent()) setLoading(false);
    });
    // Invalidates the run in flight (a newer fetcher, or unmount).
    const stop = () => {
      runId.current++;
    };
    return { promise, stop };
  }, [fetcher]);

  useEffect(() => start().stop, [start]);

  const reload = useCallback(() => {
    setLoading(true);
    return start().promise;
  }, [start]);

  return { loading, reload };
}
