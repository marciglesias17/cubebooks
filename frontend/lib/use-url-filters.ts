"use client";

// List/report filters kept in the URL query string, so a reload, the browser's
// back/forward buttons and a shared or bookmarked link restore the same view.
//
//   const [filters, setFilters] = useUrlFilters(
//     { q: "", date_from: "", date_to: "", status: "" },
//     { allowed: FILTER_RULES },
//   );
//
// The URL is the only source of truth: there is no copy in useState to keep in
// sync. Values equal to their default are left out, so a page without filters
// has a clean URL. A filter whose default is not empty (a report that opens on
// the current month) writes an explicit empty parameter (`?date_from=`) when
// the user clears it, which is how "Todo" survives a reload. Where "" is not a
// choice the control offers (`?period=` typed by hand), it reads as the default.
//
// A date range whose default follows the calendar (current month, current
// year) is written whole or not at all: `?date_from=2026-11-01&date_to=2026-11-15`
// even though the first half equals today's default, because that default is
// a different day for whoever opens the link next month.
//
// Writes go through window.history.replaceState, which the Next.js router
// picks up (useSearchParams follows) without a navigation, without a request
// to the server and without adding history entries.

import { startTransition, useCallback, useMemo, useOptimistic, useState } from "react";
import { usePathname, useSearchParams } from "next/navigation";

/** Closed list of accepted values, or a predicate for open formats (dates, ids). */
export type UrlFilterRule = readonly string[] | ((value: string) => boolean);

export type UrlFilterOptions<T> = {
  /** Per-key validation of what comes from the URL. A value that fails falls
   *  back to the default. "" (no filter) is accepted when the default is ""
   *  or the key belongs to a range; a filter with another default takes it
   *  only if its rule does (a list that includes ""). Declare it at module
   *  level so the setter keeps a stable identity. */
  allowed?: { readonly [K in keyof T]?: UrlFilterRule };
  /** Keys that form one range. They go to the URL together (see the header)
   *  and either end may be open (""). Defaults to date_from/date_to; declare
   *  it at module level too. */
  ranges?: readonly (readonly (keyof T & string)[])[];
  /** Prepended to every parameter name, for two filter sets with the same
   *  keys on one page (e.g. `prefix: "tx_"`). */
  prefix?: string;
};

/** YYYY-MM-DD and a real calendar day. */
export function isIsoDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

/** Shape check for ids of lists that load later (accounts, categories). */
export function isUuid(value: string): boolean {
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
}

/** A four-digit year. */
export function isYear(value: string): boolean {
  return /^(19|20)\d{2}$/.test(value);
}

const DATE_RANGE: readonly (readonly string[])[] = [["date_from", "date_to"]];

function accepts(rule: UrlFilterRule | undefined, value: string): boolean {
  if (rule === undefined) return true;
  return typeof rule === "function" ? rule(value) : rule.includes(value);
}

/** Whether "" is a real choice for a filter, and not just a truncated or
 *  hand-edited link (`?period=`) that has to fall back to the default. */
function acceptsEmpty(
  rule: UrlFilterRule | undefined,
  fallback: string,
  inRange: boolean,
): boolean {
  return fallback === "" || inRange || (rule !== undefined && accepts(rule, ""));
}

function readFilters<T extends Record<string, string>>(
  query: string,
  defaults: T,
  allowed: UrlFilterOptions<T>["allowed"],
  ranges: readonly (readonly string[])[],
  prefix: string,
): T {
  const params = new URLSearchParams(query);
  const values: Record<string, string> = { ...defaults };
  for (const key of Object.keys(defaults)) {
    const raw = params.get(prefix + key);
    if (raw === null) continue;
    const rule = allowed?.[key];
    const valid =
      raw === ""
        ? acceptsEmpty(rule, defaults[key], ranges.some((range) => range.includes(key)))
        : accepts(rule, raw);
    if (valid) values[key] = raw;
  }
  return values as T;
}

// --- Navigation in flight ------------------------------------------------------
//
// A filter must not be written while the router is leaving the page. The old
// page stays mounted until the next one arrives, and a late write (the
// debounced search box, an effect that corrects a filter when a list loads)
// would call replaceState with the old address; the router takes that as an
// order to go back there and the click on the link is lost.

/** Address the router was on when it started going somewhere else. */
let leaving: { from: string; at: number } | null = null;

// Safety net: a navigation that ends on the address it started from (a
// redirect back) never shows up as a change of address.
const LEAVING_LIMIT_MS = 10_000;

function currentAddress(): string {
  return window.location.pathname + window.location.search;
}

/** Called by instrumentation-client.ts on every router navigation (links,
 *  router.push/replace, back/forward); not on this hook's own writes. */
export function noteRouterTransitionStart(href: string): void {
  let target: string;
  try {
    const url = new URL(href, window.location.href);
    target = url.pathname + url.search;
  } catch {
    return;
  }
  const from = currentAddress();
  leaving = target === from ? null : { from, at: Date.now() };
}

function isLeavingPage(): boolean {
  if (leaving === null) return false;
  if (currentAddress() !== leaving.from || Date.now() - leaving.at > LEAVING_LIMIT_MS) {
    leaving = null;
    return false;
  }
  return true;
}

/**
 * Filter state backed by the query string.
 *
 * `defaults` lists every filter with the value it has when the URL does not
 * mention it; it may be computed (current month) and may be an inline object.
 * Returns the current values (same object while nothing changes, so it is safe
 * as an effect dependency) and a setter that takes a partial patch.
 */
export function useUrlFilters<T extends Record<string, string>>(
  defaults: T,
  options: UrlFilterOptions<T> = {},
): [T, (patch: Partial<T>) => void] {
  const { allowed, prefix = "" } = options;
  const ranges = (options.ranges ?? DATE_RANGE) as readonly (readonly string[])[];
  const searchParams = useSearchParams();
  const pathname = usePathname();

  // The router applies replaceState inside a transition; the optimistic copy
  // makes the new values render in the same pass as the change, which
  // controlled inputs need (a date input would otherwise snap back mid-typing).
  const [query, setOptimisticQuery] = useOptimistic(searchParams.toString());

  // Callers pass `defaults` inline: compare by content, not by identity.
  const defaultsKey = JSON.stringify(defaults);
  const stableDefaults = useMemo(() => JSON.parse(defaultsKey) as T, [defaultsKey]);

  const valuesKey = JSON.stringify(readFilters(query, stableDefaults, allowed, ranges, prefix));
  const filters = useMemo(() => JSON.parse(valuesKey) as T, [valuesKey]);

  const setFilters = useCallback(
    (patch: Partial<T>) => {
      // The router is on its way to another page, or (back/forward) the
      // address already belongs to another page while this one is still on
      // screen: these filters are not the URL's any more.
      if (isLeavingPage() || window.location.pathname !== pathname) return;
      // Start from the live URL, not from this render: two changes in one tick
      // and other consumers of the same page must not overwrite each other.
      const params = new URLSearchParams(window.location.search);
      const current = readFilters(params.toString(), stableDefaults, allowed, ranges, prefix);
      const keys = Object.keys(stableDefaults);
      const next: Record<string, string> = {};
      for (const key of keys) {
        const value = patch[key] ?? current[key];
        // "" for a filter that cannot be empty is its default, as on reading.
        const empty =
          value === "" &&
          !acceptsEmpty(
            allowed?.[key],
            stableDefaults[key],
            ranges.some((range) => range.includes(key)),
          );
        next[key] = empty ? stableDefaults[key] : value;
      }
      // A range with one end away from its default is written whole. An end
      // whose default is "" has nothing that could drift and stays out.
      const pinned = new Set<string>();
      for (const range of ranges) {
        const own = range.filter((key) => key in stableDefaults);
        if (own.some((key) => next[key] !== stableDefaults[key])) {
          for (const key of own) if (stableDefaults[key] !== "") pinned.add(key);
        }
      }
      // Every key of this set is rewritten, so values that failed validation
      // disappear from the URL with the first change.
      for (const key of keys) {
        if (next[key] === stableDefaults[key] && !pinned.has(key)) params.delete(prefix + key);
        else params.set(prefix + key, next[key]);
      }
      const query = params.toString();
      if (query === new URLSearchParams(window.location.search).toString()) return;
      startTransition(() => {
        setOptimisticQuery(query);
        window.history.replaceState(
          null,
          "",
          `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`,
        );
      });
    },
    [stableDefaults, allowed, ranges, prefix, pathname, setOptimisticQuery],
  );

  return [filters, setFilters];
}

/**
 * Runs `reset` whenever the filters change, whoever changed them: a control
 * of the page, the back/forward buttons or a link to the same page (the
 * sidebar entry while a filtered list is on its third page). Pages use it to
 * go back to the first page: `useFiltersChanged(filters, () => setOffset(0))`.
 *
 * The reset happens while rendering, before effects run, so the next data
 * request already carries both the new filters and the reset offset.
 */
export function useFiltersChanged<T>(filters: T, reset: () => void): void {
  // By content: the object identity is only a memo and may be rebuilt.
  const key = JSON.stringify(filters);
  const [seen, setSeen] = useState(key);
  if (seen !== key) {
    setSeen(key);
    reset();
  }
}
