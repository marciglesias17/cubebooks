"use client";

// Projects list: search, status filter and the per-project counters that tell
// you at a glance where the work sits. Creating opens a dialog and lands on the
// new project's sheet; everything else is edited there.

import { useCallback, useState } from "react";
import { useRouter } from "next/navigation";
import { MoreHorizontal, Plus } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, post, qs, ApiError } from "@/lib/api";
import { useUrlFilters } from "@/lib/use-url-filters";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { DataTable, type Column } from "@/components/app/data-table";
import { FilterBar, SearchInput, SelectFilter } from "@/components/app/filter-bar";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { NewProjectDialog } from "./new-project-dialog";
import {
  BILLING_LABEL,
  STATUS_BADGE,
  STATUS_LABEL,
  STATUS_OPTIONS,
  formatDate,
  formatHours,
  type ProjectRow,
} from "./shared";

// Validation of what arrives in the query string; an unknown status falls back
// to "all" instead of reaching the backend.
const FILTER_RULES = {
  status: STATUS_OPTIONS.map((option) => option.value as string),
};

export default function ProjectsPage() {
  const router = useRouter();
  const [rows, setRows] = useState<ProjectRow[] | null>(null);
  // Filters live in the URL (q, status), so a reload or a shared link restores
  // the same list.
  const [filters, setFilters] = useUrlFilters<{ q: string; status: string }>(
    { q: "", status: "" },
    { allowed: FILTER_RULES },
  );
  const [creating, setCreating] = useState(false);

  const fetchData = useCallback(async () => {
    try {
      setRows(await api<ProjectRow[]>(`/projects${qs(filters)}`));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error cargando proyectos");
    }
  }, [filters]);
  const { reload: load } = useLoad(fetchData);

  async function archive(project: ProjectRow) {
    try {
      await post(`/projects/${project.id}/archive`);
      toast.success("Proyecto archivado");
      load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error archivando");
    }
  }

  async function reactivate(project: ProjectRow) {
    try {
      await post(`/projects/${project.id}/reactivate`);
      toast.success("Proyecto reactivado");
      load();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error reactivando");
    }
  }

  // Narrow desktops keep the project, its budget, status and actions; the
  // rest steps into the row's info tooltip until there is room for it.
  const columns: Column<ProjectRow>[] = [
    {
      key: "code",
      label: "Código",
      className: "w-24",
      showFrom: "xl",
      render: (project) =>
        project.code ? <span className="font-mono text-xs">{project.code}</span> : "—",
    },
    {
      key: "name",
      label: "Proyecto",
      mobile: "title",
      render: (project) => (
        <span className="font-medium">
          <LongText text={project.name} className="max-w-40 2xl:max-w-56" />
        </span>
      ),
    },
    {
      key: "contact_name",
      label: "Cliente",
      showFrom: "lg",
      render: (project) => (
        <LongText
          text={project.contact_name ?? "Interno"}
          className="max-w-36 2xl:max-w-48"
        />
      ),
    },
    {
      key: "billing_mode",
      label: "Facturación",
      className: "w-32",
      showFrom: "2xl",
      render: (project) => BILLING_LABEL[project.billing_mode],
    },
    {
      key: "hours_logged",
      label: "Horas",
      className: "w-24 text-right",
      showFrom: "lg",
      render: (project) => (
        <span className="tabular-nums">{formatHours(project.hours_logged)}</span>
      ),
    },
    {
      key: "open_tasks",
      label: "Tareas",
      className: "w-24 text-right",
      showFrom: "xl",
      render: (project) => <span className="tabular-nums">{project.open_tasks}</span>,
    },
    {
      key: "budget_amount",
      label: "Presupuesto",
      className: "w-32 text-right",
      render: (project) =>
        project.budget_amount ? (
          <Money value={project.budget_amount} currency={project.currency} />
        ) : (
          "—"
        ),
    },
    {
      key: "due_date",
      label: "Entrega",
      className: "w-28",
      showFrom: "xl",
      render: (project) => formatDate(project.due_date),
    },
    {
      key: "status",
      label: "Estado",
      className: "w-28",
      render: (project) => (
        <Badge variant="outline" className={STATUS_BADGE[project.status]}>
          {STATUS_LABEL[project.status]}
        </Badge>
      ),
    },
    {
      key: "actions",
      label: "",
      className: "w-10 text-right",
      render: (project) => (
        // Radix portals bubble to the row's onClick; stop it here.
        <span onClick={(e) => e.stopPropagation()}>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="ghost" size="icon-sm" aria-label="Acciones">
                <MoreHorizontal className="size-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={() => router.push(`/projects/${project.id}`)}>
                Abrir
              </DropdownMenuItem>
              {project.status === "archived" ? (
                <DropdownMenuItem onSelect={() => reactivate(project)}>
                  Reactivar
                </DropdownMenuItem>
              ) : (
                <DropdownMenuItem variant="destructive" onSelect={() => archive(project)}>
                  Archivar
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </span>
      ),
    },
  ];

  return (
    <div>
      <PageHeader
        title="Proyectos"
        description="Horas, tareas y rentabilidad por proyecto"
        actions={
          <Button onClick={() => setCreating(true)}>
            <Plus className="size-4" />
            Nuevo proyecto
          </Button>
        }
      />

      <FilterBar>
        <SelectFilter
          value={filters.status}
          onChange={(status) => setFilters({ status })}
          options={STATUS_OPTIONS}
          placeholder="Estado"
          allLabel="Todos los estados"
        />
        <SearchInput
          value={filters.q}
          onChange={(q) => setFilters({ q })}
          placeholder="Buscar por nombre o código…"
          className="ml-auto"
        />
      </FilterBar>

      <DataTable
        columns={columns}
        rows={rows ?? []}
        loading={rows === null}
        rowHref={(project) => `/projects/${project.id}`}
        emptyText="Sin proyectos"
        footer={
          rows && rows.length > 0 ? (
            <span className="text-muted-foreground">
              {rows.length} proyecto{rows.length === 1 ? "" : "s"}
            </span>
          ) : undefined
        }
      />

      <NewProjectDialog open={creating} onOpenChange={setCreating} />
    </div>
  );
}
