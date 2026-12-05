"use client";

// Kanban board using the browser's own drag-and-drop events — no library.
// Cards only move between columns (the column IS the state), so there is no
// ordering logic to get wrong. Every card also carries a "Mover a…" select:
// native DnD does not fire on touch, and that select is the accessible path.

import { useState } from "react";
import { GripVertical, Play, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, post, ApiError } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { cn } from "@/lib/utils";
import { formatDate, formatHours, type Employee, type Stage, type Task } from "./shared";
import { TIMER_CHANGED_EVENT } from "@/components/app/timer-widget";

export function TaskBoard({
  projectId,
  stages,
  tasks,
  employees,
  onChanged,
}: {
  projectId: string;
  stages: Stage[];
  tasks: Task[];
  employees: Employee[];
  onChanged: () => void;
}) {
  const [dragging, setDragging] = useState<string | null>(null);
  const [over, setOver] = useState<string | null>(null);
  // Optimistic overrides while a move is in flight, keyed by task id
  const [moved, setMoved] = useState<Record<string, string>>({});

  const stageOf = (task: Task) => moved[task.id] ?? task.stage_id;

  async function move(task: Task, stageId: string) {
    if (stageOf(task) === stageId) return;
    setMoved((current) => ({ ...current, [task.id]: stageId }));
    try {
      await post(`/projects/${projectId}/tasks/${task.id}/move`, {
        stage_id: stageId,
        position: 0,
      });
      onChanged();
    } catch (err) {
      // Put the card back where it was; the reload would do it too, but this is
      // instant and does not depend on the refetch succeeding.
      setMoved((current) => {
        const next = { ...current };
        delete next[task.id];
        return next;
      });
      toast.error(err instanceof ApiError ? err.message : "Error moviendo la tarea");
    }
  }

  async function remove(task: Task) {
    if (!window.confirm(`¿Eliminar "${task.name}"? Las horas imputadas se conservan.`)) return;
    try {
      await api(`/projects/${projectId}/tasks/${task.id}`, { method: "DELETE" });
      onChanged();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error eliminando la tarea");
    }
  }

  async function startTimer(task: Task) {
    try {
      await post("/projects/timer/start", { project_id: projectId, task_id: task.id });
      toast.success("Temporizador en marcha");
      window.dispatchEvent(new Event(TIMER_CHANGED_EVENT));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error arrancando el temporizador");
    }
  }

  const employeeName = (id: string | null) =>
    id ? (employees.find((employee) => employee.id === id)?.name ?? "—") : "Sin asignar";

  return (
    <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
      {stages.map((stage) => {
        const columnTasks = tasks.filter((task) => stageOf(task) === stage.id);
        return (
          <section
            key={stage.id}
            onDragOver={(e) => {
              // Without preventDefault the browser refuses the drop outright.
              e.preventDefault();
              setOver(stage.id);
            }}
            onDragLeave={() => setOver((current) => (current === stage.id ? null : current))}
            onDrop={(e) => {
              e.preventDefault();
              setOver(null);
              const taskId = e.dataTransfer.getData("text/plain") || dragging;
              const task = tasks.find((candidate) => candidate.id === taskId);
              if (task) move(task, stage.id);
            }}
            className={cn(
              "rounded-lg border bg-card p-3 transition-colors",
              over === stage.id && "border-ring bg-accent/40",
            )}
          >
            <header className="mb-2 flex items-center gap-2">
              <h2 className="text-sm font-semibold">{stage.name}</h2>
              <Badge variant="outline">{columnTasks.length}</Badge>
            </header>

            <div className="space-y-2">
              {columnTasks.length === 0 && (
                <p className="rounded-md border border-dashed px-3 py-6 text-center text-xs text-muted-foreground">
                  Suelta aquí una tarea
                </p>
              )}
              {columnTasks.map((task) => (
                <article
                  key={task.id}
                  draggable
                  onDragStart={(e) => {
                    e.dataTransfer.setData("text/plain", task.id);
                    e.dataTransfer.effectAllowed = "move";
                    setDragging(task.id);
                  }}
                  onDragEnd={() => setDragging(null)}
                  className={cn(
                    "rounded-md border bg-background p-2 shadow-sm",
                    dragging === task.id && "opacity-50",
                  )}
                >
                  <div className="flex items-start gap-1.5">
                    <GripVertical className="mt-0.5 size-4 shrink-0 cursor-grab text-muted-foreground" />
                    <div className="min-w-0 flex-1">
                      <div className="text-sm font-medium">{task.name}</div>
                      <div className="mt-0.5 text-xs text-muted-foreground">
                        {employeeName(task.assignee_employee_id)}
                        {task.estimate_hours ? ` · ${formatHours(task.estimate_hours)}` : ""}
                        {task.due_date ? ` · ${formatDate(task.due_date)}` : ""}
                      </div>
                    </div>
                  </div>

                  <div className="mt-2 flex items-center gap-1">
                    <Select value={stageOf(task) ?? ""} onValueChange={(v) => move(task, v)}>
                      <SelectTrigger className="h-7 flex-1 text-xs" aria-label="Mover a">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {stages.map((target) => (
                          <SelectItem key={target.id} value={target.id}>
                            {target.name}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      aria-label="Empezar a contar tiempo"
                      onClick={() => startTimer(task)}
                    >
                      <Play className="size-3.5" />
                    </Button>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      aria-label="Eliminar tarea"
                      onClick={() => remove(task)}
                    >
                      <Trash2 className="size-3.5" />
                    </Button>
                  </div>
                </article>
              ))}
            </div>
          </section>
        );
      })}
    </div>
  );
}
