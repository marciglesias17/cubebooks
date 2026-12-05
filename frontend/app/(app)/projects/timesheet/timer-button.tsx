"use client";

// Timer control for the weekly timesheet. There is no project in context here,
// so starting one asks which project; stopping just stops whatever is running.

import { useCallback, useEffect, useState } from "react";
import { Play, Square } from "lucide-react";
import { toast } from "sonner";
import { api, post, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { TIMER_CHANGED_EVENT } from "@/components/app/timer-widget";
import type { ProjectRow } from "../shared";

type RunningTimer = { id: string; project_name: string | null };

export function TimesheetTimerButton({ onStopped }: { onStopped?: () => void }) {
  const [timer, setTimer] = useState<RunningTimer | null>(null);
  const [projects, setProjects] = useState<ProjectRow[]>([]);
  const [picking, setPicking] = useState(false);
  const [projectId, setProjectId] = useState("");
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

  useEffect(() => {
    if (!picking) return;
    api<ProjectRow[]>("/projects")
      .then(setProjects)
      .catch(() => setProjects([]));
  }, [picking]);

  async function stop() {
    setBusy(true);
    try {
      await post("/projects/timer/stop");
      toast.success("Contador parado; las horas quedan en borrador");
      window.dispatchEvent(new Event(TIMER_CHANGED_EVENT));
      await load();
      onStopped?.();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error parando el contador");
    } finally {
      setBusy(false);
    }
  }

  async function start() {
    if (!projectId) {
      toast.error("Elige un proyecto");
      return;
    }
    setBusy(true);
    try {
      await post("/projects/timer/start", { project_id: projectId });
      toast.success("Contador en marcha");
      window.dispatchEvent(new Event(TIMER_CHANGED_EVENT));
      setPicking(false);
      await load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error arrancando el contador");
    } finally {
      setBusy(false);
    }
  }

  if (timer) {
    return (
      <Button variant="destructive" disabled={busy} onClick={stop}>
        <Square className="size-4" />
        Parar contador
      </Button>
    );
  }

  return (
    <>
      <Button disabled={busy} onClick={() => setPicking(true)}>
        <Play className="size-4" />
        Empezar contador
      </Button>
      <Dialog open={picking} onOpenChange={setPicking}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Empezar contador</DialogTitle>
          </DialogHeader>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="timer-project">Proyecto</Label>
            <Select value={projectId} onValueChange={setProjectId}>
              <SelectTrigger id="timer-project" className="w-full">
                <SelectValue placeholder="Elige un proyecto" />
              </SelectTrigger>
              <SelectContent>
                {projects.map((p) => (
                  <SelectItem key={p.id} value={p.id}>
                    {p.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPicking(false)}>
              Cancelar
            </Button>
            <Button onClick={start} disabled={busy}>
              Empezar
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
