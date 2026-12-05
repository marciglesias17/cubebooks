"use client";

// Tasks, as a drag-and-drop board or as a flat list. Both views move cards
// through the same /tasks/{id}/move endpoint, so the state never diverges.

import { useCallback, useEffect, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, post, ApiError } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { EmptyState } from "@/components/app/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { TaskBoard } from "./task-board";
import {
  formatDate,
  formatHours,
  type Employee,
  type ProjectTabProps,
  type Task,
} from "./shared";

const NO_ASSIGNEE = "__none__";

export function TasksTab({ project }: ProjectTabProps) {
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [employees, setEmployees] = useState<Employee[]>([]);
  const [name, setName] = useState("");
  const [stageId, setStageId] = useState(project.stages[0]?.id ?? "");
  const [assignee, setAssignee] = useState(NO_ASSIGNEE);
  const [estimate, setEstimate] = useState("");
  const [saving, setSaving] = useState(false);
  const [view, setView] = useState("board"); // board | list

  const fetchData = useCallback(async () => {
    try {
      setTasks(await api<Task[]>(`/projects/${project.id}/tasks`));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error cargando tareas");
    }
  }, [project.id]);
  const { reload: load } = useLoad(fetchData);

  useEffect(() => {
    api<Employee[]>("/payroll/employees")
      .then(setEmployees)
      .catch(() => setEmployees([]));
  }, []);

  async function createTask() {
    if (!name.trim()) {
      toast.error("La tarea necesita un nombre");
      return;
    }
    setSaving(true);
    try {
      await post(`/projects/${project.id}/tasks`, {
        name: name.trim(),
        stage_id: stageId || null,
        assignee_employee_id: assignee === NO_ASSIGNEE ? null : assignee,
        estimate_hours: estimate === "" ? null : estimate,
      });
      setName("");
      setEstimate("");
      load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error creando la tarea");
    } finally {
      setSaving(false);
    }
  }

  async function moveTask(task: Task, targetStageId: string) {
    // Optimistic: the board should feel instant, and a failed move is rare
    // enough to fix by reloading.
    const previous = tasks;
    setTasks(
      (current) =>
        current?.map((t) => (t.id === task.id ? { ...t, stage_id: targetStageId } : t)) ?? null,
    );
    try {
      await post(`/projects/${project.id}/tasks/${task.id}/move`, {
        stage_id: targetStageId,
        position: 0,
      });
      load();
    } catch (err) {
      setTasks(previous);
      toast.error(err instanceof ApiError ? err.message : "Error moviendo la tarea");
    }
  }

  async function removeTask(task: Task) {
    if (!window.confirm(`¿Eliminar la tarea "${task.name}"? Las horas imputadas se conservan.`)) {
      return;
    }
    try {
      await api(`/projects/${project.id}/tasks/${task.id}`, { method: "DELETE" });
      toast.success("Tarea eliminada");
      load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error eliminando la tarea");
    }
  }

  const employeeName = (id: string | null) =>
    id ? (employees.find((e) => e.id === id)?.name ?? "—") : "Sin asignar";

  return (
    <div className="space-y-4">
      <Card>
        <CardContent className="grid items-end gap-3 px-4 py-4 sm:grid-cols-5">
          <div className="grid gap-2 sm:col-span-2">
            <Label htmlFor="task-name">Nueva tarea</Label>
            <Input
              id="task-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Maquetar la home"
              onKeyDown={(e) => {
                if (e.key === "Enter") createTask();
              }}
            />
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="task-stage">Columna</Label>
            <Select value={stageId} onValueChange={setStageId}>
              <SelectTrigger id="task-stage" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {project.stages.map((stage) => (
                  <SelectItem key={stage.id} value={stage.id}>
                    {stage.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="task-assignee">Responsable</Label>
            <Select value={assignee} onValueChange={setAssignee}>
              <SelectTrigger id="task-assignee" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={NO_ASSIGNEE}>Sin asignar</SelectItem>
                {employees.map((employee) => (
                  <SelectItem key={employee.id} value={employee.id}>
                    {employee.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex gap-2">
            <div className="grid flex-1 gap-2">
              <Label htmlFor="task-estimate">Estimación</Label>
              <Input
                id="task-estimate"
                type="number"
                min="0"
                step="0.25"
                value={estimate}
                onChange={(e) => setEstimate(e.target.value)}
                placeholder="h"
              />
            </div>
            <Button className="self-end" onClick={createTask} disabled={saving}>
              <Plus className="size-4" />
            </Button>
          </div>
        </CardContent>
      </Card>

      <Tabs value={view} onValueChange={setView}>
        <TabsList>
          <TabsTrigger value="board">Tablero</TabsTrigger>
          <TabsTrigger value="list">Lista</TabsTrigger>
        </TabsList>
      </Tabs>

      {tasks === null ? (
        <Skeleton className="h-40 w-full" />
      ) : tasks.length === 0 ? (
        <EmptyState
          title="Sin tareas"
          description="Añade la primera tarea para empezar a organizar el proyecto."
        />
      ) : view === "board" ? (
        <TaskBoard
          projectId={project.id}
          stages={project.stages}
          tasks={tasks}
          employees={employees}
          onChanged={load}
        />
      ) : (
        <div className="space-y-4">
          {project.stages.map((stage) => {
            const stageTasks = tasks.filter((task) => task.stage_id === stage.id);
            return (
              <div key={stage.id}>
                <div className="mb-2 flex items-center gap-2">
                  <h2 className="text-sm font-semibold">{stage.name}</h2>
                  <Badge variant="outline">{stageTasks.length}</Badge>
                  {stage.is_done && (
                    <span className="text-xs text-muted-foreground">completa las tareas</span>
                  )}
                </div>
                {stageTasks.length === 0 ? (
                  <p className="rounded-md border border-dashed px-3 py-4 text-sm text-muted-foreground">
                    Nada en esta columna
                  </p>
                ) : (
                  <div className="space-y-2">
                    {stageTasks.map((task) => (
                      <Card key={task.id}>
                        <CardContent className="flex flex-wrap items-center gap-3 px-4 py-3">
                          <div className="min-w-0 flex-1">
                            <div className="truncate text-sm font-medium">{task.name}</div>
                            <div className="mt-0.5 truncate text-xs text-muted-foreground">
                              {employeeName(task.assignee_employee_id)}
                              {task.estimate_hours
                                ? ` · ${formatHours(task.estimate_hours)}`
                                : ""}
                              {task.due_date ? ` · vence ${formatDate(task.due_date)}` : ""}
                              {task.billable ? "" : " · no facturable"}
                            </div>
                          </div>
                          <Select
                            value={task.stage_id ?? ""}
                            onValueChange={(value) => moveTask(task, value)}
                          >
                            <SelectTrigger className="h-8 w-40" aria-label="Mover a">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              {project.stages.map((target) => (
                                <SelectItem key={target.id} value={target.id}>
                                  {target.name}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                          <Button
                            variant="ghost"
                            size="icon-sm"
                            aria-label="Eliminar tarea"
                            onClick={() => removeTask(task)}
                          >
                            <Trash2 className="size-4" />
                          </Button>
                        </CardContent>
                      </Card>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
