"use client";

// Project overview: the numbers you want before opening anything else, plus the
// plain data of the sheet. Hours and profitability land here in later phases.

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { formatMoney } from "@/lib/api";
import { Card, CardContent } from "@/components/ui/card";
import { StatCard } from "@/components/app/stat-card";
import {
  BILLING_LABEL,
  STATUS_LABEL,
  formatDate,
  formatHours,
  type ProjectTabProps,
  type Task,
} from "./shared";

export function OverviewTab({ project }: ProjectTabProps) {
  const [tasks, setTasks] = useState<Task[]>([]);

  useEffect(() => {
    api<Task[]>(`/projects/${project.id}/tasks`)
      .then(setTasks)
      .catch(() => setTasks([]));
  }, [project.id]);

  const open = tasks.filter((task) => task.completed_at === null).length;
  const estimated = tasks.reduce((total, task) => total + Number(task.estimate_hours ?? 0), 0);

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard
          title="Presupuesto"
          value={
            project.budget_amount
              ? formatMoney(project.budget_amount, project.currency)
              : "—"
          }
          hint={project.budget_hours ? `${formatHours(project.budget_hours)} previstas` : undefined}
        />
        <StatCard title="Horas estimadas" value={formatHours(estimated)} hint="Suma de tareas" />
        <StatCard title="Tareas abiertas" value={open} hint={`${tasks.length} en total`} />
        <StatCard
          title="Tarifa"
          value={project.hourly_rate ? formatMoney(project.hourly_rate, project.currency) : "—"}
          hint="Por hora, por defecto"
        />
      </div>

      <Card>
        <CardContent className="grid gap-x-8 gap-y-3 px-4 py-4 sm:grid-cols-2">
          <InfoRow label="Cliente" value={project.contact_name ?? "Proyecto interno"} />
          <InfoRow label="Estado" value={STATUS_LABEL[project.status]} />
          <InfoRow label="Facturación" value={BILLING_LABEL[project.billing_mode]} />
          <InfoRow label="Código" value={project.code ?? "—"} />
          <InfoRow label="Inicio" value={formatDate(project.start_date)} />
          <InfoRow label="Entrega" value={formatDate(project.due_date)} />
          <InfoRow
            label="Equipo"
            value={
              project.members.length
                ? project.members.map((member) => member.employee_name ?? "—").join(", ")
                : "Sin asignar"
            }
          />
          <InfoRow label="Columnas" value={project.stages.map((s) => s.name).join(" → ")} />
        </CardContent>
      </Card>

      {project.description && (
        <Card>
          <CardContent className="px-4 py-4">
            <div className="text-xs font-medium text-muted-foreground">Descripción</div>
            <p className="mt-1 whitespace-pre-wrap text-sm">{project.description}</p>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

function InfoRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-dashed pb-2 last:border-0">
      <dt className="shrink-0 text-xs font-medium text-muted-foreground">{label}</dt>
      <dd className="truncate text-right text-sm">{value}</dd>
    </div>
  );
}
