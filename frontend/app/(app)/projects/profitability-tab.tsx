"use client";

// Does this project pay for itself? Invoiced revenue against the cost of the
// hours put into it plus the purchases charged to it. Every figure comes from
// the server, including the percentages.

import { useCallback, useState } from "react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, formatMoney, ApiError } from "@/lib/api";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { StatCard } from "@/components/app/stat-card";
import { formatHours, formatPct, type ProjectTabProps } from "./shared";

export type Profitability = {
  currency: string;
  revenue: { invoiced: string; draft_pending: string };
  costs: { labour: string; expenses: string; total: string };
  margin: string;
  margin_pct: string | null;
  hours: {
    logged: string;
    billable: string;
    approved: string;
    invoiced: string;
    budget: string | null;
    without_cost: string;
  };
  budget: {
    amount: string | null;
    consumed_pct: string | null;
    hours_consumed_pct: string | null;
  };
};

export function ProfitabilityTab({ project }: ProjectTabProps) {
  const [data, setData] = useState<Profitability | null>(null);

  const fetchData = useCallback(async () => {
    try {
      setData(await api<Profitability>(`/projects/${project.id}/profitability`));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error cargando la rentabilidad");
    }
  }, [project.id]);
  useLoad(fetchData);

  if (!data) return <Skeleton className="h-64 w-full" />;

  const money = (value: string) => formatMoney(value, data.currency);
  const negative = Number(data.margin) < 0;
  const uncosted = Number(data.hours.without_cost) > 0;

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard
          title="Facturado"
          value={money(data.revenue.invoiced)}
          hint={
            Number(data.revenue.draft_pending) > 0
              ? `${money(data.revenue.draft_pending)} en borrador`
              : "Base imponible, sin IGI"
          }
        />
        <StatCard
          title="Costes"
          value={money(data.costs.total)}
          hint={`${money(data.costs.labour)} horas · ${money(data.costs.expenses)} gastos`}
        />
        <StatCard
          title="Margen"
          value={<span className={negative ? "text-destructive" : ""}>{money(data.margin)}</span>}
          hint={data.margin_pct === null ? "Sin ingresos todavía" : formatPct(data.margin_pct)}
        />
        <StatCard
          title="Horas dedicadas"
          value={formatHours(data.hours.logged)}
          hint={
            data.hours.budget
              ? `de ${formatHours(data.hours.budget)} previstas`
              : `${formatHours(data.hours.billable)} facturables`
          }
        />
      </div>

      {uncosted && (
        <Alert>
          <AlertDescription>
            {formatHours(data.hours.without_cost)} no tienen coste calculado, así que no
            cuentan en el margen. Pon el salario del empleado o un coste por hora en su
            ficha, o en el equipo del proyecto.
          </AlertDescription>
        </Alert>
      )}

      <div className="grid gap-3 md:grid-cols-2">
        <Card>
          <CardContent className="px-4 py-4">
            <h2 className="mb-2 text-sm font-semibold">Cuenta del proyecto</h2>
            <dl className="space-y-1.5 text-sm">
              <Row label="Facturado (base)" value={money(data.revenue.invoiced)} />
              <Row label="Pendiente de emitir" value={money(data.revenue.draft_pending)} muted />
              <Row label="Coste de las horas" value={`− ${money(data.costs.labour)}`} />
              <Row label="Gastos imputados" value={`− ${money(data.costs.expenses)}`} />
              <div className="border-t pt-1.5">
                <Row
                  label="Margen"
                  value={money(data.margin)}
                  strong
                  negative={negative}
                />
              </div>
            </dl>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="px-4 py-4">
            <h2 className="mb-2 text-sm font-semibold">Horas</h2>
            <dl className="space-y-1.5 text-sm">
              <Row label="Dedicadas" value={formatHours(data.hours.logged)} />
              <Row label="Facturables" value={formatHours(data.hours.billable)} />
              <Row label="Aprobadas sin facturar" value={formatHours(data.hours.approved)} />
              <Row label="Ya facturadas" value={formatHours(data.hours.invoiced)} />
              {data.hours.budget && (
                <Row
                  label="Presupuestadas"
                  value={`${formatHours(data.hours.budget)}${
                    data.budget.hours_consumed_pct
                      ? ` · ${formatPct(data.budget.hours_consumed_pct)} consumido`
                      : ""
                  }`}
                />
              )}
              {data.budget.amount && (
                <Row
                  label="Presupuesto"
                  value={`${money(data.budget.amount)}${
                    data.budget.consumed_pct ? ` · ${formatPct(data.budget.consumed_pct)} facturado` : ""
                  }`}
                />
              )}
            </dl>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}

function Row({
  label,
  value,
  muted,
  strong,
  negative,
}: {
  label: string;
  value: string;
  muted?: boolean;
  strong?: boolean;
  negative?: boolean;
}) {
  return (
    <div className="flex items-baseline justify-between gap-4">
      <dt className={muted ? "text-muted-foreground" : ""}>{label}</dt>
      <dd
        className={[
          "tabular-nums",
          strong ? "font-bold" : "",
          negative ? "text-destructive" : "",
          muted ? "text-muted-foreground" : "",
        ].join(" ")}
      >
        {value}
      </dd>
    </div>
  );
}
