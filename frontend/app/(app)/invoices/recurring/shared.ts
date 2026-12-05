// Shared types and helpers for the recurring invoices pages.

export type Frequency = "weekly" | "monthly" | "quarterly" | "yearly";

/** Line stored on the template; numbers may arrive as decimal strings. */
export type TemplateLine = {
  description: string;
  qty: string | number;
  unit_price: string | number;
  discount_pct: string | number;
  tax_id: string | null;
};

export type RecurringRow = {
  id: string;
  name: string;
  contact_id: string;
  contact_name: string | null;
  frequency: Frequency;
  interval: number;
  next_run_date: string;
  end_date: string | null;
  auto_issue: boolean;
  auto_send: boolean;
  currency: string;
  payment_method: string | null;
  tags: string[] | null;
  notes: string | null;
  template_lines: TemplateLine[] | null;
  active: boolean;
  last_run_at: string | null;
  next_amount: string | null;
};

export type RunRow = {
  run_date: string;
  status: string;
  invoice_id: string | null;
  invoice_full_number: string | null;
  amount_total: string | null;
  error: string | null;
};

export const FREQUENCIES: Record<Frequency, { label: string; unit: string }> = {
  weekly: { label: "Semanal", unit: "semanas" },
  monthly: { label: "Mensual", unit: "meses" },
  quarterly: { label: "Trimestral", unit: "trimestres" },
  yearly: { label: "Anual", unit: "años" },
};

/** "Mensual", or "Mensual · cada 3 meses" when the interval is > 1. */
export function frequencyLabel(frequency: string, interval: number): string {
  const meta = FREQUENCIES[frequency as Frequency];
  if (!meta) return frequency;
  return interval > 1 ? `${meta.label} · cada ${interval} ${meta.unit}` : meta.label;
}

/** Today as YYYY-MM-DD in local time, comparable to backend date strings. */
export function todayIso(): string {
  const now = new Date();
  const month = `${now.getMonth() + 1}`.padStart(2, "0");
  const day = `${now.getDate()}`.padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}
