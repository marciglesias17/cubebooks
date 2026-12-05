"use client";

// Create or edit one time entry. Shared by the project's hours tab, the weekly
// timesheet and the timer (which opens it pre-filled when you stop).

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { useSeedOnOpen } from "@/hooks/use-seed-on-open";
import { api, post, put, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import {
  formatDuration,
  parseDuration,
  todayIso,
  type Employee,
  type ProjectRow,
  type Task,
  type TimeEntry,
} from "./shared";

const NO_TASK = "__none__";

export type TimeEntryDraft = {
  project_id?: string;
  task_id?: string | null;
  employee_id?: string;
  entry_date?: string;
  minutes?: number;
  description?: string | null;
};

export function TimeEntryDialog({
  open,
  onOpenChange,
  entry,
  draft,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Editing an existing entry; omit to create a new one. */
  entry?: TimeEntry | null;
  /** Pre-filled values when creating (project page, stopped timer, grid cell). */
  draft?: TimeEntryDraft;
  onSaved: () => void;
}) {
  const [projects, setProjects] = useState<ProjectRow[]>([]);
  // Tasks belong to the project they were fetched for; with another project
  // selected (or none) the list is empty until its own answer arrives.
  const [fetchedTasks, setFetchedTasks] = useState<{ projectId: string; items: Task[] } | null>(
    null,
  );
  const [employees, setEmployees] = useState<Employee[]>([]);
  const [projectId, setProjectId] = useState("");
  const [taskId, setTaskId] = useState(NO_TASK);
  const [employeeId, setEmployeeId] = useState("");
  const [entryDate, setEntryDate] = useState(todayIso());
  const [duration, setDuration] = useState("");
  const [description, setDescription] = useState("");
  const [billable, setBillable] = useState(true);
  const [rate, setRate] = useState("");
  const [saving, setSaving] = useState(false);

  // Seed the form every time the dialog opens, so a reopened dialog never shows
  // the previous entry's values.
  useSeedOnOpen(open, [entry, draft], () => {
    const source = entry ?? draft ?? {};
    setProjectId(source.project_id ?? "");
    setTaskId(source.task_id ?? NO_TASK);
    setEmployeeId(("employee_id" in source && source.employee_id) || "");
    setEntryDate(source.entry_date ?? todayIso());
    setDuration(formatDuration(source.minutes ?? 0));
    setDescription(source.description ?? "");
    setBillable(entry ? entry.billable : true);
    // Only the price typed by hand; an inherited one stays as a placeholder so
    // saving without touching the field does not freeze it.
    setRate(entry?.manual_hourly_rate ? String(Number(entry.manual_hourly_rate)) : "");
  });

  useEffect(() => {
    if (!open) return;
    api<ProjectRow[]>("/projects")
      .then(setProjects)
      .catch(() => setProjects([]));
    api<Employee[]>("/payroll/employees")
      .then(setEmployees)
      .catch(() => setEmployees([]));
  }, [open]);

  useEffect(() => {
    if (!projectId) return;
    let cancelled = false;
    const done = (items: Task[]) => {
      if (!cancelled) setFetchedTasks({ projectId, items });
    };
    api<Task[]>(`/projects/${projectId}/tasks`)
      .then(done)
      .catch(() => done([]));
    return () => {
      cancelled = true;
    };
  }, [projectId]);
  const tasks = fetchedTasks?.projectId === projectId ? fetchedTasks.items : [];

  async function save() {
    const minutes = parseDuration(duration);
    if (minutes === null) {
      toast.error("No entiendo esa duración. Prueba con 1:30, 1,5 o 90m");
      return;
    }
    if (!minutes) {
      toast.error("La duración no puede ser cero");
      return;
    }
    if (!projectId) {
      toast.error("Elige un proyecto");
      return;
    }
    const body = {
      project_id: projectId,
      task_id: taskId === NO_TASK ? null : taskId,
      employee_id: employeeId || null,
      entry_date: entryDate,
      hours: (minutes / 60).toFixed(4),
      description: description || null,
      billable,
      hourly_rate: rate === "" ? null : rate,
    };
    setSaving(true);
    try {
      if (entry) {
        await put(`/projects/time/entries/${entry.id}`, body);
      } else {
        await post("/projects/time/entries", body);
      }
      toast.success(entry ? "Horas actualizadas" : "Horas imputadas");
      onOpenChange(false);
      onSaved();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error guardando las horas");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{entry ? "Editar horas" : "Imputar horas"}</DialogTitle>
        </DialogHeader>
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="grid gap-2 sm:col-span-2">
            <Label htmlFor="entry-project">Proyecto</Label>
            <Select value={projectId} onValueChange={setProjectId}>
              <SelectTrigger id="entry-project" className="w-full">
                <SelectValue placeholder="Elige un proyecto" />
              </SelectTrigger>
              <SelectContent>
                {projects.map((project) => (
                  <SelectItem key={project.id} value={project.id}>
                    {project.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="entry-task">Tarea</Label>
            <Select value={taskId} onValueChange={setTaskId}>
              <SelectTrigger id="entry-task" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={NO_TASK}>Sin tarea</SelectItem>
                {tasks.map((task) => (
                  <SelectItem key={task.id} value={task.id}>
                    {task.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="entry-employee">Persona</Label>
            <Select value={employeeId} onValueChange={setEmployeeId}>
              <SelectTrigger id="entry-employee" className="w-full">
                <SelectValue placeholder="Yo" />
              </SelectTrigger>
              <SelectContent>
                {employees.map((employee) => (
                  <SelectItem key={employee.id} value={employee.id}>
                    {employee.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="entry-date">Fecha</Label>
            <Input
              id="entry-date"
              type="date"
              value={entryDate}
              onChange={(e) => setEntryDate(e.target.value)}
            />
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="entry-duration">Duración</Label>
            <Input
              id="entry-duration"
              value={duration}
              onChange={(e) => setDuration(e.target.value)}
              placeholder="1:30, 1,5 o 90m"
            />
          </div>
          <div className="grid gap-2 sm:col-span-2">
            <Label htmlFor="entry-rate">Tarifa por hora</Label>
            <Input
              id="entry-rate"
              type="number"
              min="0"
              step="0.01"
              value={rate}
              onChange={(e) => setRate(e.target.value)}
              placeholder={
                entry?.hourly_rate && !entry.manual_hourly_rate
                  ? `${Number(entry.hourly_rate)} € heredados`
                  : "Se hereda de la tarea o del proyecto"
              }
            />
            <p className="text-xs text-muted-foreground">
              Déjalo vacío para usar la tarifa de la tarea, del equipo o del proyecto.
            </p>
          </div>
          <div className="grid gap-2 sm:col-span-2">
            <Label htmlFor="entry-description">Descripción</Label>
            <Textarea
              id="entry-description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={2}
            />
          </div>
          <div className="flex items-center gap-2 sm:col-span-2">
            <Switch id="entry-billable" checked={billable} onCheckedChange={setBillable} />
            <Label htmlFor="entry-billable">Facturable</Label>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancelar
          </Button>
          <Button onClick={save} disabled={saving}>
            {saving ? "Guardando…" : "Guardar"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
