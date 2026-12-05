"use client";

// Shared payroll bits: Spanish month names, run types and the status chip.

import { StatusBadge } from "@/components/app/status-badge";

export const MONTH_NAMES = [
  "Enero",
  "Febrero",
  "Marzo",
  "Abril",
  "Mayo",
  "Junio",
  "Julio",
  "Agosto",
  "Septiembre",
  "Octubre",
  "Noviembre",
  "Diciembre",
];

export type PayrollRunStatus = "draft" | "confirmed" | "paid";

export type PayrollRun = {
  id: string;
  year: number;
  month: number;
  status: PayrollRunStatus;
  employees: number;
  gross_total: string;
  net_total: string;
  cass_total: string;
  irpf_total: string;
  confirmed_at: string | null;
};

// draft/paid reuse the global map (label overridden for paid); confirmed is
// payroll-specific, so both label and color come from here.
export function RunStatusBadge({ status }: { status: PayrollRunStatus }) {
  if (status === "confirmed") {
    return (
      <StatusBadge
        status={status}
        label="Contabilizada"
        className="border-blue-200 bg-blue-100 text-blue-700"
      />
    );
  }
  if (status === "paid") return <StatusBadge status={status} label="Pagada" />;
  return <StatusBadge status="draft" />;
}

/** Format a date as YYYY-MM-DD in local time. */
export function isoToday(): string {
  const now = new Date();
  const month = `${now.getMonth() + 1}`.padStart(2, "0");
  const day = `${now.getDate()}`.padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}
