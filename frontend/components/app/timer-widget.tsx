"use client";

// Running-timer pill, mounted in the app shell so it survives navigation.
//
// There is no global store in this app, so the widget owns its state and stays
// in sync three ways: it reloads on mount, polls slowly, and listens for a
// window event that anything starting or stopping a timer dispatches. The
// elapsed time is always derived from the server's started_at, so two open tabs
// agree and a sleeping laptop does not drift.

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Square, Timer } from "lucide-react";
import { toast } from "sonner";
import { api, post, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";

export const TIMER_CHANGED_EVENT = "cubebooks:timer-changed";

type RunningTimer = {
  id: string;
  project_id: string;
  project_name: string | null;
  task_name: string | null;
  started_at: string | null;
};

const POLL_MS = 60_000;

/** "1:05:09" from a start instant. The backend sends naive UTC, so treat it
 *  as UTC explicitly instead of letting the browser guess local time. */
function elapsedLabel(startedAt: string, now: number): string {
  const start = Date.parse(startedAt.endsWith("Z") ? startedAt : `${startedAt}Z`);
  const seconds = Math.max(0, Math.floor((now - start) / 1000));
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = seconds % 60;
  const pad = (value: number) => String(value).padStart(2, "0");
  return hours > 0 ? `${hours}:${pad(minutes)}:${pad(rest)}` : `${minutes}:${pad(rest)}`;
}

export function TimerWidget() {
  const router = useRouter();
  const [timer, setTimer] = useState<RunningTimer | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [stopping, setStopping] = useState(false);

  const load = useCallback(
    () =>
      api<RunningTimer | null>("/projects/timer/current")
        .then(setTimer)
        // A 403 here just means this organization has no projects module; the
        // widget should stay quiet rather than shout on every page.
        .catch(() => setTimer(null)),
    [],
  );

  useEffect(() => {
    load();
    const poll = setInterval(load, POLL_MS);
    window.addEventListener(TIMER_CHANGED_EVENT, load);
    return () => {
      clearInterval(poll);
      window.removeEventListener(TIMER_CHANGED_EVENT, load);
    };
  }, [load]);

  // Only tick while something is actually running.
  useEffect(() => {
    if (!timer?.started_at) return;
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, [timer?.started_at]);

  async function stop() {
    setStopping(true);
    try {
      await post("/projects/timer/stop");
      toast.success("Temporizador parado; las horas quedan en borrador");
      setTimer(null);
      router.refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error parando el temporizador");
    } finally {
      setStopping(false);
    }
  }

  // Tell the stylesheet a pill is on screen: below md the toasts are lifted
  // above it (globals.css) instead of covering it.
  const running = Boolean(timer?.started_at);
  useEffect(() => {
    if (!running) return;
    document.documentElement.dataset.cbTimer = "1";
    return () => {
      delete document.documentElement.dataset.cbTimer;
    };
  }, [running]);

  if (!timer?.started_at) return null;

  return (
    // Below md it sits just above the fixed tab bar (3.5rem + the iOS
    // home-indicator inset) and never grows wider than the screen.
    <div className="fixed bottom-4 right-4 z-50 flex max-w-[calc(100vw-2rem)] items-center gap-2 rounded-full border bg-card px-3 py-2 shadow-lg max-md:bottom-[calc(4.5rem_+_env(safe-area-inset-bottom))]">
      <Timer className="size-4 shrink-0 text-violet-600" />
      <div className="min-w-0">
        <div className="truncate text-xs font-medium">
          {timer.project_name ?? "Proyecto"}
          {timer.task_name ? ` · ${timer.task_name}` : ""}
        </div>
        <div className="text-sm font-bold tabular-nums">
          {elapsedLabel(timer.started_at, now)}
        </div>
      </div>
      <Button size="icon-sm" variant="destructive" className="shrink-0" aria-label="Parar" disabled={stopping} onClick={stop}>
        <Square className="size-3.5" />
      </Button>
    </div>
  );
}
