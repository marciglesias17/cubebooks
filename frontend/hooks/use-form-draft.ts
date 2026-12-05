"use client";

// Local drafts for the long editors. On a phone a tap on a tab, the back
// gesture or iOS discarding the installed app in the background throws the
// form state away; this keeps a copy in localStorage and brings it back the
// next time the same form opens.
//
// Keys are `cb-draft:{user}:{org}:{type}:{id|new}`, so a draft never shows up
// for another user or organization on a shared device. Drafts expire after
// seven days, are removed once the form is saved and are all dropped on
// logout.
//
// A draft also remembers the record it was typed on top of. When the record
// has changed on the server since (edited from another device), the draft is
// not put back by itself: the form shows the fresh data and the notice offers
// to apply only the fields the user had touched.

import { useCallback, useEffect, useRef, useState } from "react";
import { useSession } from "@/components/app/session-context";

const PREFIX = "cb-draft:";
const MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;
const DEBOUNCE_MS = 500;

/** `base` is the form as the server had it when the draft was written. */
type Stored = { v: 1; t: number; state: unknown; base?: unknown };

// ---- Storage (never throws: private mode, quota, disabled storage) -----------

function readDraft(key: string): Stored | null {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Stored;
    if (parsed?.v !== 1 || typeof parsed.t !== "number") return null;
    if (Date.now() - parsed.t > MAX_AGE_MS) return null;
    return parsed;
  } catch {
    return null;
  }
}

function writeDraft(key: string, serialized: string, base: string) {
  try {
    window.localStorage.setItem(
      key,
      `{"v":1,"t":${Date.now()},"base":${base},"state":${serialized}}`,
    );
  } catch {
    /* storage full or unavailable: the draft is a convenience, not a promise */
  }
}

function removeDraft(key: string) {
  try {
    window.localStorage.removeItem(key);
  } catch {
    /* ignore */
  }
}

let purged = false;

/** Drop expired or unreadable drafts, once per page load. */
function purgeExpired() {
  if (purged) return;
  purged = true;
  try {
    const stale: string[] = [];
    for (let i = 0; i < window.localStorage.length; i++) {
      const key = window.localStorage.key(i);
      if (key?.startsWith(PREFIX) && readDraft(key) === null) stale.push(key);
    }
    stale.forEach(removeDraft);
  } catch {
    /* ignore */
  }
}

/**
 * Remove every stored draft. Called on logout: what one person left unsaved
 * (salaries, customer data) must not stay readable on a shared device.
 */
export function forgetDrafts(): void {
  dirtyForms.clear();
  try {
    const keys: string[] = [];
    for (let i = 0; i < window.localStorage.length; i++) {
      const key = window.localStorage.key(i);
      if (key?.startsWith(PREFIX)) keys.push(key);
    }
    keys.forEach(removeDraft);
  } catch {
    /* ignore */
  }
}

// ---- Drafts written on top of an older version of the record ---------------

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * The fields of `draft.state` that differ from `draft.base` — what the user
 * actually changed — laid over the current form. Without a usable base (or
 * for a state that is not a plain object) the whole draft is taken.
 */
function applyTouched(current: unknown, draft: Stored): unknown {
  const { state, base } = draft;
  if (!isRecord(current) || !isRecord(state) || !isRecord(base)) return state;
  const merged: Record<string, unknown> = { ...current };
  for (const key of Object.keys(state)) {
    if (JSON.stringify(state[key]) !== JSON.stringify(base[key])) merged[key] = state[key];
  }
  return merged;
}

// ---- Dirty-form registry -----------------------------------------------------

const dirtyForms = new Set<symbol>();

/**
 * True while some mounted form holds changes that are not saved on the server.
 * Meant for the shell, which must not remount the page under such a form when
 * the app comes back to the foreground.
 */
export function hasUnsavedForm(): boolean {
  return dirtyForms.size > 0;
}

// ---- Hook ----------------------------------------------------------------------

type Options<T> = {
  /** Kind of form: "invoice", "quote", "employee"... */
  type: string;
  /** Record id; leave empty for the "new" form. */
  id?: string | null;
  /** The form state to keep. Must be JSON-serializable. */
  state: T;
  /**
   * False until the form shows its real starting point (record loaded,
   * defaults seeded) and is editable. The state at the moment this turns true
   * is the baseline: only changes on top of it are stored.
   */
  ready: boolean;
  /** Puts a state back into the form: a recovered draft, or the baseline. */
  restore: (state: T) => void;
};

export type FormDraft = {
  /** A stored draft was put into the form. */
  restored: boolean;
  /**
   * A stored draft exists but the record changed on the server after it was
   * written: nothing was put back, the user decides with apply() or discard().
   */
  conflict: boolean;
  /** Lay the changes of the conflicting draft over the fresh record. */
  apply: () => void;
  /** Throw the stored draft away and go back to what the server has. */
  discard: () => void;
  /** Call after a successful save or delete: the stored draft is dropped. */
  clear: () => void;
  /** Hide the notice and keep the recovered values. */
  dismiss: () => void;
};

export function useFormDraft<T>({ type, id, state, ready, restore }: Options<T>): FormDraft {
  const serialized = JSON.stringify(state);
  const [notice, setNotice] = useState<"restored" | "conflict" | null>(null);

  // The shell's identity, so the key always follows the session on screen: no
  // lookup to wait for and nothing cached across a change of user.
  const session = useSession();
  const scope = session ? `${session.id}:${session.active_organization_id ?? "none"}` : null;

  const token = useRef<symbol | null>(null);
  const keyRef = useRef<string | null>(null);
  const baseline = useRef<string | null>(null);
  // A stored draft the user has not decided about yet (see `conflict`).
  const pending = useRef<Stored | null>(null);
  const latest = useRef(serialized);
  const restoreRef = useRef(restore);

  useEffect(() => {
    latest.current = serialized;
    restoreRef.current = restore;
  });

  /** Write the draft now, or drop it when the form is back at its baseline. */
  const persist = useCallback(() => {
    const key = keyRef.current;
    if (!key || baseline.current === null) return;
    token.current ??= Symbol("form");
    if (latest.current === baseline.current) {
      // An undecided draft stays stored until the user applies or discards it.
      if (pending.current) return;
      removeDraft(key);
      dirtyForms.delete(token.current);
    } else {
      if (pending.current) {
        // The user went on editing the fresh record: that is the draft now.
        pending.current = null;
        setNotice(null);
      }
      writeDraft(key, latest.current, baseline.current);
      dirtyForms.add(token.current);
    }
  }, []);

  // Activation: fix the baseline, then recover a stored draft if there is one.
  // It all happens in the commit that makes the form editable, so nothing the
  // user types can be overwritten by a late restore.
  useEffect(() => {
    if (!ready || !scope) return;
    baseline.current = latest.current;
    purgeExpired();
    const key = `${PREFIX}${scope}:${type}:${id || "new"}`;
    keyRef.current = key;
    const draft = readDraft(key);
    if (draft !== null) {
      if (JSON.stringify(draft.state) === baseline.current) {
        removeDraft(key);
      } else if (
        // A new form has no server record to be out of date with.
        !id ||
        (draft.base !== undefined && JSON.stringify(draft.base) === baseline.current)
      ) {
        restoreRef.current(draft.state as T);
        setNotice("restored");
      } else {
        pending.current = draft;
        setNotice("conflict");
      }
    }
    return () => {
      // Leaving the form (tab tap, back gesture): keep what was typed.
      persist();
      if (token.current) dirtyForms.delete(token.current);
      keyRef.current = null;
      baseline.current = null;
      pending.current = null;
    };
  }, [ready, scope, type, id, persist]);

  // Debounced save on every change.
  useEffect(() => {
    if (!ready) return;
    const timer = window.setTimeout(persist, DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [serialized, ready, persist]);

  // iOS may freeze or discard the app without ever unmounting anything, so
  // flush as soon as the page goes to the background.
  useEffect(() => {
    if (!ready) return;
    const onHide = () => {
      if (document.visibilityState === "hidden") persist();
    };
    window.addEventListener("pagehide", persist);
    document.addEventListener("visibilitychange", onHide);
    return () => {
      window.removeEventListener("pagehide", persist);
      document.removeEventListener("visibilitychange", onHide);
    };
  }, [ready, persist]);

  const clear = useCallback(() => {
    // What is on screen is now what the server has.
    baseline.current = latest.current;
    pending.current = null;
    if (keyRef.current) removeDraft(keyRef.current);
    if (token.current) dirtyForms.delete(token.current);
    setNotice(null);
  }, []);

  const discard = useCallback(() => {
    pending.current = null;
    if (baseline.current !== null) {
      latest.current = baseline.current;
      restoreRef.current(JSON.parse(baseline.current) as T);
    }
    if (keyRef.current) removeDraft(keyRef.current);
    if (token.current) dirtyForms.delete(token.current);
    setNotice(null);
  }, []);

  const apply = useCallback(() => {
    const draft = pending.current;
    if (!draft || baseline.current === null) return;
    pending.current = null;
    const merged = applyTouched(JSON.parse(latest.current), draft);
    if (JSON.stringify(merged) === baseline.current) {
      // Every change of the draft is already on the server.
      if (keyRef.current) removeDraft(keyRef.current);
      setNotice(null);
      return;
    }
    restoreRef.current(merged as T);
    setNotice("restored");
  }, []);

  const dismiss = useCallback(() => setNotice(null), []);

  return {
    restored: notice === "restored",
    conflict: notice === "conflict",
    apply,
    discard,
    clear,
    dismiss,
  };
}
