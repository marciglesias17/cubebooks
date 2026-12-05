"use client";

// Hours logged on this project: review, approve in bulk, edit or delete.
// Only approved hours can be billed, so this tab is the gate before invoicing.

import { useCallback, useMemo, useState } from "react";
import { Check, MoreHorizontal, Pencil, Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, post, ApiError } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { DataTable, type Column } from "@/components/app/data-table";
import { StatCard } from "@/components/app/stat-card";
import { LongText } from "@/components/app/long-text";
import { TimeEntryDialog } from "./time-entry-dialog";
import {
  TIME_STATUS_BADGE,
  TIME_STATUS_LABEL,
  formatDate,
  formatDuration,
  formatHours,
  type ProjectTabProps,
  type TimeEntry,
} from "./shared";

export function HoursTab({ project }: ProjectTabProps) {
  const [entries, setEntries] = useState<TimeEntry[] | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [editing, setEditing] = useState<TimeEntry | null>(null);
  const [creating, setCreating] = useState(false);
  const [approving, setApproving] = useState(false);

  const fetchData = useCallback(async () => {
    try {
      setEntries(await api<TimeEntry[]>(`/projects/${project.id}/time-entries`));
      setSelected(new Set());
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error cargando las horas");
    }
  }, [project.id]);
  const { reload: load } = useLoad(fetchData);

  const totals = useMemo(() => {
    const rows = entries ?? [];
    const sum = (filter: (entry: TimeEntry) => boolean) =>
      rows.filter(filter).reduce((total, entry) => total + entry.minutes, 0) / 60;
    return {
      all: sum(() => true),
      draft: sum((entry) => entry.status === "draft"),
      approved: sum((entry) => entry.status === "approved"),
      invoiced: sum((entry) => entry.status === "invoiced"),
    };
  }, [entries]);

  const approvable = (entries ?? []).filter((entry) => entry.status === "draft");

  function toggle(id: string) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function approveSelected() {
    if (selected.size === 0) return;
    setApproving(true);
    try {
      await post("/projects/time/entries/approve", { entry_ids: [...selected] });
      toast.success("Horas aprobadas");
      load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error aprobando las horas");
    } finally {
      setApproving(false);
    }
  }

  async function remove(entry: TimeEntry) {
    if (!window.confirm("¿Eliminar esta imputación?")) return;
    try {
      await api(`/projects/time/entries/${entry.id}`, { method: "DELETE" });
      load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error eliminando");
    }
  }

  const columns: Column<TimeEntry>[] = [
    {
      key: "select",
      label: "",
      className: "w-8",
      render: (entry) =>
        entry.status === "draft" ? (
          <span onClick={(e) => e.stopPropagation()}>
            <Checkbox
              checked={selected.has(entry.id)}
              onCheckedChange={() => toggle(entry.id)}
              aria-label="Seleccionar imputación"
            />
          </span>
        ) : null,
    },
    {
      key: "entry_date",
      label: "Fecha",
      className: "w-28",
      render: (entry) => formatDate(entry.entry_date),
    },
    {
      key: "employee_name",
      label: "Persona",
      mobile: "title",
      showFrom: "xl",
      render: (entry) => entry.employee_name ?? "—",
    },
    {
      key: "task_name",
      label: "Tarea",
      render: (entry) =>
        entry.task_name ? (
          <LongText text={entry.task_name} className="max-w-32 2xl:max-w-56" />
        ) : (
          "—"
        ),
    },
    {
      key: "description",
      label: "Descripción",
      showFrom: "lg",
      render: (entry) =>
        entry.description ? (
          <span className="text-muted-foreground">
            <LongText text={entry.description} className="max-w-36 2xl:max-w-72" />
          </span>
        ) : (
          "—"
        ),
    },
    {
      key: "minutes",
      label: "Tiempo",
      className: "w-24 text-right",
      render: (entry) => (
        <span className="tabular-nums">{formatDuration(entry.minutes) || "0:00"}</span>
      ),
    },
    {
      key: "hourly_rate",
      label: "Tarifa",
      className: "w-24 text-right",
      showFrom: "xl",
      render: (entry) =>
        entry.billable ? (
          <span className="tabular-nums">
            {entry.hourly_rate ? `${Number(entry.hourly_rate)} €/h` : "sin tarifa"}
          </span>
        ) : (
          <span className="text-muted-foreground">no facturable</span>
        ),
    },
    {
      key: "status",
      label: "Estado",
      className: "w-28",
      render: (entry) => (
        <Badge variant="outline" className={TIME_STATUS_BADGE[entry.status]}>
          {TIME_STATUS_LABEL[entry.status]}
        </Badge>
      ),
    },
    {
      key: "actions",
      label: "",
      className: "w-20 text-right",
      render: (entry) => (
        <span className="flex justify-end gap-1" onClick={(e) => e.stopPropagation()}>
          <Button
            variant="ghost"
            size="icon-sm"
            className="max-md:hidden"
            aria-label="Editar"
            disabled={entry.status === "invoiced"}
            onClick={() => setEditing(entry)}
          >
            <Pencil className="size-4" />
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            className="max-md:hidden"
            aria-label="Eliminar"
            disabled={entry.status === "invoiced"}
            onClick={() => remove(entry)}
          >
            <Trash2 className="size-4" />
          </Button>
          {/* Below md the two 28px icons sit too close for a finger: one
              44px trigger opens a menu with full-width rows instead. */}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                variant="ghost"
                className="size-11 md:hidden"
                aria-label="Acciones"
                disabled={entry.status === "invoiced"}
              >
                <MoreHorizontal className="size-5" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem className="min-h-11" onSelect={() => setEditing(entry)}>
                <Pencil className="size-4" />
                Editar
              </DropdownMenuItem>
              <DropdownMenuItem
                className="min-h-11"
                variant="destructive"
                onSelect={() => remove(entry)}
              >
                <Trash2 className="size-4" />
                Eliminar
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </span>
      ),
    },
  ];

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard title="Horas totales" value={formatHours(totals.all)} />
        <StatCard title="Sin aprobar" value={formatHours(totals.draft)} />
        <StatCard
          title="Aprobadas"
          value={formatHours(totals.approved)}
          hint="Listas para facturar"
        />
        <StatCard title="Facturadas" value={formatHours(totals.invoiced)} />
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button onClick={() => setCreating(true)}>
          <Plus className="size-4" />
          Imputar horas
        </Button>
        <Button
          variant="outline"
          disabled={selected.size === 0 || approving}
          onClick={approveSelected}
        >
          <Check className="size-4" />
          Aprobar {selected.size > 0 ? `(${selected.size})` : ""}
        </Button>
        {approvable.length > 0 && (
          <Button
            variant="ghost"
            onClick={() => setSelected(new Set(approvable.map((entry) => entry.id)))}
          >
            Seleccionar las {approvable.length} sin aprobar
          </Button>
        )}
      </div>

      <DataTable
        columns={columns}
        rows={entries ?? []}
        loading={entries === null}
        emptyText="Sin horas imputadas"
      />

      <TimeEntryDialog
        open={creating}
        onOpenChange={setCreating}
        draft={{ project_id: project.id }}
        onSaved={load}
      />
      <TimeEntryDialog
        open={editing !== null}
        onOpenChange={(open) => !open && setEditing(null)}
        entry={editing}
        onSaved={load}
      />
    </div>
  );
}
