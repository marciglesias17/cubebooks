"use client";

// Payroll runs: one row per generated month for the selected year, plus a
// month picker + button to generate a new run.

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { put } from "@/lib/api";
import { isIsoDate, useUrlFilters } from "@/lib/use-url-filters";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Plus } from "lucide-react";
import { api, post, qs, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { DataTable, type Column } from "@/components/app/data-table";
import { DateRangeFilter, FilterBar } from "@/components/app/filter-bar";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { MONTH_NAMES, RunStatusBadge, type PayrollRun } from "./shared";

// Validation of what arrives in the query string; a malformed date falls back
// to the default period.
const FILTER_RULES = { date_from: isIsoDate, date_to: isIsoDate };

export default function PayrollPage() {
  const router = useRouter();
  const currentYear = new Date().getFullYear();

  const [month, setMonth] = useState(new Date().getMonth() + 1);
  // Standard period filter (same control as every list page); the runs API is
  // year-keyed, so fetch every year the range touches and filter by month.
  // The period lives in the URL (date_from, date_to) and defaults to the
  // current year; "Todo" stays as `?date_from=&date_to=` so it survives a reload.
  const [filters, setFilters] = useUrlFilters(
    { date_from: `${currentYear}-01-01`, date_to: `${currentYear}-12-31` },
    { allowed: FILTER_RULES },
  );
  const rangeKey = `${filters.date_from}|${filters.date_to}`;
  const [runs, setRuns] = useState<{ key: string; data: PayrollRun[] } | null>(null);
  const [generating, setGenerating] = useState(false);
  const year = currentYear;  // generation target defaults to the current year

  const refresh = useCallback(() => {
    const { date_from: from, date_to: to } = filters;
    // One request per year: keep the span bounded whatever the dates say (a
    // year half typed in the date field, or a link with a date in year 1).
    const clampYear = (y: number) => Math.min(Math.max(y, currentYear - 30), currentYear + 1);
    const fromYear = clampYear(from ? Number(from.slice(0, 4)) : currentYear - 5);
    const toYear = clampYear(to ? Number(to.slice(0, 4)) : currentYear);
    const yearSpan = Array.from(
      { length: Math.max(1, toYear - fromYear + 1) },
      (_, i) => fromYear + i,
    );
    Promise.all(yearSpan.map((y) => api<PayrollRun[]>(`/payroll/runs${qs({ year: y })}`)))
      .then((results) => {
        const inRange = results.flat().filter((run) => {
          const monthStart = `${run.year}-${String(run.month).padStart(2, "0")}-01`;
          return (!from || monthStart >= from.slice(0, 8) + "01") && (!to || monthStart <= to);
        });
        inRange.sort((a, b) => b.year - a.year || b.month - a.month);
        setRuns({ key: `${from}|${to}`, data: inRange });
      })
      .catch(console.error);
  }, [filters, currentYear]);

  useEffect(refresh, [refresh]);

  async function generate() {
    setGenerating(true);
    try {
      const run = await post<PayrollRun>("/payroll/runs", { year, month });
      toast.success(`Nómina de ${MONTH_NAMES[month - 1].toLowerCase()} ${year} generada`);
      if (run?.id) {
        router.push(`/payroll/${run.id}`);
      } else {
        refresh();
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        toast.error(`La nómina de ${MONTH_NAMES[month - 1].toLowerCase()} ${year} ya existe`);
      } else {
        toast.error(err instanceof ApiError ? err.message : "Error");
      }
    } finally {
      setGenerating(false);
    }
  }

  // Narrow desktops keep month, gross, net and status; head count and the
  // withholdings move into the month's info tooltip until lg.
  const columns: Column<PayrollRun>[] = [
    {
      key: "month",
      label: "Mes",
      render: (run) => <span className="font-medium">{MONTH_NAMES[run.month - 1]}</span>,
    },
    {
      key: "employees",
      label: "Empleados",
      className: "text-right tabular-nums",
      showFrom: "lg",
    },
    {
      key: "gross_total",
      label: "Bruto",
      className: "text-right",
      render: (run) => <Money value={run.gross_total} />,
    },
    {
      key: "irpf_total",
      label: "IRPF",
      className: "text-right",
      showFrom: "lg",
      render: (run) => <Money value={run.irpf_total} />,
    },
    {
      key: "cass_total",
      label: "CASS",
      className: "text-right",
      showFrom: "lg",
      render: (run) => <Money value={run.cass_total} />,
    },
    {
      key: "net_total",
      label: "Neto",
      className: "text-right",
      render: (run) => <Money value={run.net_total} />,
    },
    {
      key: "status",
      label: "Estado",
      render: (run) => <RunStatusBadge status={run.status} />,
    },
  ];

  const loading = runs === null || runs.key !== rangeKey;

  return (
    <div>
      <PageHeader
        title="Nóminas"
        description="Nóminas mensuales de la plantilla"
        actions={
          <>
            <Select value={String(month)} onValueChange={(v) => setMonth(Number(v))}>
              <SelectTrigger className="h-9 w-36 bg-card">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {MONTH_NAMES.map((name, i) => (
                  <SelectItem key={name} value={String(i + 1)}>
                    {name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Button onClick={generate} disabled={generating}>
              <Plus className="size-4" />
              {generating
                ? "Generando…"
                : `Generar nómina de ${MONTH_NAMES[month - 1].toLowerCase()}`}
            </Button>
          </>
        }
      />

      <AutoPayrollCard />

      <FilterBar>
        <DateRangeFilter
          from={filters.date_from}
          to={filters.date_to}
          onChange={(date_from, date_to) => setFilters({ date_from, date_to })}
        />
      </FilterBar>

      <DataTable
        columns={columns}
        rows={loading ? [] : runs.data}
        loading={loading}
        rowHref={(run) => `/payroll/${run.id}`}
        emptyText="Sin nóminas este año"
      />
    </div>
  );
}

// ---- Automatic monthly generation (worker cron + panel settings) --------------

type PayrollSettings = { auto_generate: boolean; day_of_month: number; auto_confirm: boolean };

function AutoPayrollCard() {
  const [cfg, setCfg] = useState<PayrollSettings | null>(null);

  useEffect(() => {
    api<{ value: PayrollSettings }>("/settings/values/payroll")
      .then((r) => setCfg(r.value))
      .catch(() => setCfg(null)); // non-admins simply don't see the card
  }, []);

  async function save(next: PayrollSettings) {
    setCfg(next);
    try {
      await put("/settings/values/payroll", next);
      toast.success("Configuración guardada");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  if (!cfg) return null;
  return (
    <Card className="mb-4">
      <CardHeader>
        <CardTitle className="text-base">Generación automática</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-wrap items-center gap-6">
        <div className="flex items-center gap-2">
          <Switch checked={cfg.auto_generate}
            onCheckedChange={(v) => save({ ...cfg, auto_generate: v })} />
          <Label>Generar la nómina de cada mes automáticamente</Label>
        </div>
        <div className="flex items-center gap-2">
          <Label>A partir del día</Label>
          <Input type="number" min={1} max={28} className="w-20"
            value={cfg.day_of_month}
            onChange={(e) => setCfg({ ...cfg, day_of_month: Number(e.target.value) })}
            onBlur={() => save(cfg)} />
        </div>
        <div className="flex items-center gap-2">
          <Switch checked={cfg.auto_confirm}
            onCheckedChange={(v) => save({ ...cfg, auto_confirm: v })} />
          <Label>
            Contabilizar sin revisión
            <span className="ml-1 text-xs text-muted-foreground">(genera el asiento solo)</span>
          </Label>
        </div>
      </CardContent>
    </Card>
  );
}

