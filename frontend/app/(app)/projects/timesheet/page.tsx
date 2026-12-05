"use client";

// Weekly timesheet: one row per project (and task), one column per weekday.
//
// Each cell saves on blur. Because saves are independent requests that can come
// back out of order, every cell keeps a token of its last save and ignores any
// response that is not the latest one — otherwise a slow first request could
// overwrite a faster second one.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, Plus } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, post, put, qs, ApiError } from "@/lib/api";
import { isIsoDate, isUuid, isYear, useUrlFilters } from "@/lib/use-url-filters";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { EmptyState } from "@/components/app/empty-state";
import { PageHeader } from "@/components/app/page-header";
import { TimesheetTimerButton } from "./timer-button";
import { Skeleton } from "@/components/ui/skeleton";
import {
  WEEKDAY_LABELS,
  addDays,
  formatDuration,
  formatHours,
  parseDuration,
  parseIsoDate,
  startOfWeek,
  todayIso,
  type Employee,
  type ProjectRow,
  type TimeEntry,
} from "../shared";

// What the URL may carry: any real day (the page snaps it to its Monday) and
// an employee id, checked by shape because the list loads later.
const FILTER_RULES = { week: isWeekDate, employee_id: isUuid };

// A real day of a plausible year. A date input reports complete but absurd
// dates while the year is being typed (0002-06-10, 0020-06-10...); those must
// not move the week.
function isWeekDate(value: string): boolean {
  return isIsoDate(value) && isYear(value.slice(0, 4));
}

type RowKey = string; // `${project_id}:${task_id ?? ""}`

function rowKey(projectId: string, taskId: string | null): RowKey {
  return `${projectId}:${taskId ?? ""}`;
}

export default function TimesheetPage() {
  const [employees, setEmployees] = useState<Employee[]>([]);
  // The employee behind the logged-in user: whose week opens by default.
  const [myEmployeeId, setMyEmployeeId] = useState("");
  // Week and person live in the URL (?week=2026-11-16&employee_id=<uuid>).
  // The current week and the user's own employee are the defaults, so they
  // are left out and a clean link opens "my week" for whoever follows it.
  const thisWeek = startOfWeek(todayIso());
  const [filters, setFilters] = useUrlFilters(
    { week: thisWeek, employee_id: myEmployeeId },
    { allowed: FILTER_RULES },
  );
  const weekStart = filters.week ? startOfWeek(filters.week) : thisWeek;
  const employeeId = filters.employee_id || myEmployeeId;
  const setWeekStart = (week: string) => setFilters({ week });
  const setEmployeeId = (id: string) => setFilters({ employee_id: id });
  // The date input keeps its own text while it has the focus: the week snaps
  // to its Monday, and writing that back on every keystroke would rewrite the
  // field under the user. null = show the week.
  const [weekText, setWeekText] = useState<string | null>(null);
  const [entries, setEntries] = useState<TimeEntry[] | null>(null);
  const [projects, setProjects] = useState<ProjectRow[]>([]);
  const [extraRows, setExtraRows] = useState<RowKey[]>([]);
  const [adding, setAdding] = useState("");
  // Cell -> token of the newest in-flight save
  const saveTokens = useRef<Record<string, number>>({});

  const days = useMemo(
    () => Array.from({ length: 7 }, (_, index) => addDays(weekStart, index)),
    [weekStart],
  );

  useEffect(() => {
    api<Employee[]>("/payroll/employees")
      .then(setEmployees)
      .catch(() => setEmployees([]));
    api<ProjectRow[]>("/projects")
      .then(setProjects)
      .catch(() => setProjects([]));
    // Default to the employee behind the logged-in user
    api<{ employee_id: string | null }>("/projects/time/me")
      .then((me) => me.employee_id && setMyEmployeeId(me.employee_id))
      .catch(() => undefined);
  }, []);

  // A link to an employee that is not in the list (removed, other
  // organization) falls back to the user's own week.
  useEffect(() => {
    if (employees.length === 0 || !filters.employee_id) return;
    if (filters.employee_id === myEmployeeId) return;
    if (!employees.some((employee) => employee.id === filters.employee_id)) {
      setFilters({ employee_id: myEmployeeId });
    }
  }, [employees, filters.employee_id, myEmployeeId, setFilters]);

  const fetchData = useCallback(async () => {
    if (!employeeId) {
      setEntries([]);
      return;
    }
    try {
      setEntries(
        await api<TimeEntry[]>(
          `/projects/time/entries${qs({
            employee_id: employeeId,
            date_from: weekStart,
            date_to: addDays(weekStart, 6),
          })}`,
        ),
      );
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error cargando la semana");
    }
  }, [employeeId, weekStart]);
  const { reload: load } = useLoad(fetchData);

  // One row per project/task combination that has hours this week, plus the
  // rows the user added by hand.
  const rows = useMemo(() => {
    const map = new Map<RowKey, { project_id: string; task_id: string | null; label: string }>();
    for (const entry of entries ?? []) {
      map.set(rowKey(entry.project_id, entry.task_id), {
        project_id: entry.project_id,
        task_id: entry.task_id,
        label: entry.task_name
          ? `${entry.project_name ?? "—"} · ${entry.task_name}`
          : (entry.project_name ?? "—"),
      });
    }
    for (const key of extraRows) {
      if (map.has(key)) continue;
      const [projectId] = key.split(":");
      const project = projects.find((candidate) => candidate.id === projectId);
      map.set(key, {
        project_id: projectId,
        task_id: null,
        label: project?.name ?? "—",
      });
    }
    return [...map.entries()].map(([key, value]) => ({ key, ...value }));
  }, [entries, extraRows, projects]);

  function entryFor(projectId: string, taskId: string | null, day: string) {
    return (entries ?? []).find(
      (entry) =>
        entry.project_id === projectId &&
        (entry.task_id ?? null) === taskId &&
        entry.entry_date === day,
    );
  }

  async function saveCell(
    projectId: string,
    taskId: string | null,
    day: string,
    raw: string,
  ) {
    const minutes = parseDuration(raw);
    if (minutes === null) {
      toast.error("No entiendo esa duración. Prueba con 1:30, 1,5 o 90m");
      load();
      return;
    }
    const existing = entryFor(projectId, taskId, day);
    if (existing && existing.status === "invoiced") {
      toast.error("Esas horas ya están facturadas");
      return;
    }
    if (!existing && minutes === 0) return;
    if (existing && existing.minutes === minutes) return;

    const cell = `${rowKey(projectId, taskId)}:${day}`;
    const token = (saveTokens.current[cell] ?? 0) + 1;
    saveTokens.current[cell] = token;

    try {
      if (existing && minutes === 0) {
        await api(`/projects/time/entries/${existing.id}`, { method: "DELETE" });
      } else if (existing) {
        await put(`/projects/time/entries/${existing.id}`, {
          project_id: projectId,
          task_id: taskId,
          employee_id: employeeId,
          entry_date: day,
          hours: (minutes / 60).toFixed(4),
          description: existing.description,
          billable: existing.billable,
        });
      } else {
        await post("/projects/time/entries", {
          project_id: projectId,
          task_id: taskId,
          employee_id: employeeId,
          entry_date: day,
          hours: (minutes / 60).toFixed(4),
          billable: true,
        });
      }
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error guardando");
    } finally {
      // A newer save for this cell already went out: let that one refresh.
      if (saveTokens.current[cell] === token) load();
    }
  }

  const dayTotal = (day: string) =>
    (entries ?? [])
      .filter((entry) => entry.entry_date === day)
      .reduce((total, entry) => total + entry.minutes, 0);

  const weekTotal = (entries ?? []).reduce((total, entry) => total + entry.minutes, 0);

  return (
    <div className="space-y-4">
      <PageHeader
        title="Parte de horas"
        description="Imputa tu semana proyecto a proyecto"
        backHref="/projects"
        actions={
          <>
          <TimesheetTimerButton onStopped={load} />
          <Select value={employeeId} onValueChange={setEmployeeId}>
            <SelectTrigger className="w-52" aria-label="Persona">
              <SelectValue placeholder="Elige a la persona" />
            </SelectTrigger>
            <SelectContent>
              {employees.map((employee) => (
                <SelectItem key={employee.id} value={employee.id}>
                  {employee.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          </>
        }
      />

      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="outline"
          size="icon-sm"
          aria-label="Semana anterior"
          onClick={() => setWeekStart(addDays(weekStart, -7))}
        >
          <ChevronLeft className="size-4" />
        </Button>
        <Button variant="outline" onClick={() => setWeekStart(startOfWeek(todayIso()))}>
          Esta semana
        </Button>
        <Button
          variant="outline"
          size="icon-sm"
          aria-label="Semana siguiente"
          onClick={() => setWeekStart(addDays(weekStart, 7))}
        >
          <ChevronRight className="size-4" />
        </Button>
        <Input
          type="date"
          className="w-40"
          aria-label="Ir a la semana de"
          value={weekText ?? weekStart}
          onChange={(e) => {
            const value = e.target.value;
            setWeekText(value);
            if (isWeekDate(value)) setWeekStart(startOfWeek(value));
          }}
          onBlur={() => setWeekText(null)}
        />
        <span className="ml-auto text-sm text-muted-foreground">
          Total semana: <strong className="tabular-nums">{formatHours(weekTotal / 60)}</strong>
        </span>
      </div>

      {!employeeId ? (
        <EmptyState
          title="Elige a la persona"
          description="Tu usuario no está enlazado a ningún empleado. Enlázalo en su ficha o elige uno arriba."
        />
      ) : entries === null ? (
        <Skeleton className="h-64 w-full" />
      ) : (
        <div className="overflow-x-auto rounded-lg border bg-card">
          {/* Below md the grid scrolls sideways: the project column stays
              pinned (opaque background, capped width) so each row keeps its name. */}
          <table className="w-full min-w-3xl text-sm">
            <thead>
              <tr className="border-b">
                <th className="px-3 py-2 text-left font-medium max-md:sticky max-md:left-0 max-md:z-10 max-md:max-w-[120px] max-md:bg-card">
                  Proyecto
                </th>
                {days.map((day, index) => (
                  <th key={day} className="w-20 px-2 py-2 text-center font-medium">
                    <div>{WEEKDAY_LABELS[index]}</div>
                    <div className="text-xs font-normal text-muted-foreground">
                      {parseIsoDate(day).getDate()}
                    </div>
                  </th>
                ))}
                <th className="w-20 px-3 py-2 text-right font-medium">Total</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 && (
                <tr>
                  <td colSpan={9} className="px-3 py-8 text-center text-muted-foreground">
                    Sin horas esta semana. Añade una fila para empezar.
                  </td>
                </tr>
              )}
              {rows.map((row) => {
                const total = days.reduce(
                  (sum, day) => sum + (entryFor(row.project_id, row.task_id, day)?.minutes ?? 0),
                  0,
                );
                return (
                  <tr key={row.key} className="border-b last:border-0">
                    <td className="max-w-64 truncate px-3 py-1.5 max-md:sticky max-md:left-0 max-md:z-10 max-md:max-w-[120px] max-md:bg-card">
                      {row.label}
                    </td>
                    {days.map((day) => {
                      const entry = entryFor(row.project_id, row.task_id, day);
                      return (
                        <td key={day} className="px-1 py-1">
                          <Input
                            className="h-8 text-center tabular-nums"
                            // Numeric keypad with a decimal comma on phones
                            // ("1,5" = 1:30); desktop keyboards are unaffected.
                            inputMode="decimal"
                            aria-label={`${row.label} ${day}`}
                            defaultValue={formatDuration(entry?.minutes ?? 0)}
                            disabled={entry?.status === "invoiced"}
                            key={`${row.key}:${day}:${entry?.minutes ?? 0}`}
                            onBlur={(e) =>
                              saveCell(row.project_id, row.task_id, day, e.target.value)
                            }
                            onKeyDown={(e) => {
                              if (e.key === "Enter") e.currentTarget.blur();
                            }}
                          />
                        </td>
                      );
                    })}
                    <td className="px-3 py-1.5 text-right tabular-nums">
                      {formatDuration(total) || "—"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
            <tfoot>
              <tr className="border-t bg-muted/40">
                <td className="px-3 py-2 font-medium max-md:sticky max-md:left-0 max-md:z-10 max-md:max-w-[120px] max-md:bg-card">Total</td>
                {days.map((day) => (
                  <td key={day} className="px-2 py-2 text-center font-medium tabular-nums">
                    {formatDuration(dayTotal(day)) || "—"}
                  </td>
                ))}
                <td className="px-3 py-2 text-right font-bold tabular-nums">
                  {formatDuration(weekTotal) || "—"}
                </td>
              </tr>
            </tfoot>
          </table>
        </div>
      )}

      {employeeId && (
        <div className="flex flex-wrap items-end gap-2">
          <Select value={adding} onValueChange={setAdding}>
            <SelectTrigger className="w-64" aria-label="Añadir proyecto">
              <SelectValue placeholder="Añadir un proyecto a la semana" />
            </SelectTrigger>
            <SelectContent>
              {projects.map((project) => (
                <SelectItem key={project.id} value={project.id}>
                  {project.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button
            variant="outline"
            disabled={!adding}
            onClick={() => {
              setExtraRows((current) => [...new Set([...current, rowKey(adding, null)])]);
              setAdding("");
            }}
          >
            <Plus className="size-4" />
            Añadir fila
          </Button>
        </div>
      )}
    </div>
  );
}
