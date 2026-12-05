"use client";

// Start/stop the timer for this project, from the project header so it is
// reachable from every tab.
//
// It used to live only as a small icon on a kanban card, which meant a project
// with no tasks had no way to start one at all, and everybody else had to know
// to look inside the board. The floating pill only appears once something is
// already running, so there was nothing to discover.

import { useCallback, useEffect, useState } from "react";
import { Play, Square } from "lucide-react";
import { toast } from "sonner";
import { api, post, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { TIMER_CHANGED_EVENT } from "@/components/app/timer-widget";

type RunningTimer = { id: string; project_id: string; started_at: string | null };

export function ProjectTimerButton({
  projectId,
  onStopped,
}: {
  projectId: string;
  onStopped?: () => void;
}) {
  const [timer, setTimer] = useState<RunningTimer | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    () =>
      api<RunningTimer | null>("/projects/timer/current")
        .then(setTimer)
        .catch(() => setTimer(null)),
    [],
  );

  useEffect(() => {
    load();
    window.addEventListener(TIMER_CHANGED_EVENT, load);
    return () => window.removeEventListener(TIMER_CHANGED_EVENT, load);
  }, [load]);

  async function toggle() {
    setBusy(true);
    try {
      if (timer) {
        await post("/projects/timer/stop");
        toast.success("Contador parado; las horas quedan en borrador");
        onStopped?.();
      } else {
        await post("/projects/timer/start", { project_id: projectId });
        toast.success("Contador en marcha");
      }
      window.dispatchEvent(new Event(TIMER_CHANGED_EVENT));
      await load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error con el contador");
    } finally {
      setBusy(false);
    }
  }

  // A timer running on *another* project still has to be stoppable from here —
  // there is only one per person, and hiding the button would strand it.
  const elsewhere = timer !== null && timer.project_id !== projectId;

  return (
    <Button
      variant={timer ? "destructive" : "default"}
      disabled={busy}
      onClick={toggle}
      title={elsewhere ? "Tienes un contador en marcha en otro proyecto" : undefined}
    >
      {timer ? <Square className="size-4" /> : <Play className="size-4" />}
      {timer ? (elsewhere ? "Parar el contador en curso" : "Parar contador") : "Empezar contador"}
    </Button>
  );
}
