"use client";

// Quote status metadata shared by the list page and the editor. Quotes reuse
// the invoice status enum but with their own lifecycle and masculine Spanish
// labels (presupuesto), so the generic StatusBadge mapping is overridden here.

import { StatusBadge } from "@/components/app/status-badge";

type QuoteStatusStyle = { label: string; className?: string };

// className overrides win over the StatusBadge defaults via tailwind-merge;
// statuses without one keep the base style (draft gray, issued/sent blue).
export const QUOTE_STATUS: Record<string, QuoteStatusStyle> = {
  draft: { label: "Borrador" },
  issued: { label: "Emitido" },
  sent: { label: "Enviado" },
  accepted: { label: "Aceptado", className: "border-emerald-200 bg-emerald-100 text-emerald-700" },
  rejected: { label: "Rechazado", className: "border-red-200 bg-red-100 text-red-700" },
  invoiced: { label: "Facturado", className: "border-blue-200 bg-blue-100 text-blue-700" },
};

export const QUOTE_STATUS_OPTIONS = Object.entries(QUOTE_STATUS).map(([value, meta]) => ({
  value,
  label: meta.label,
}));

// Lifecycle gates mirrored from the backend transitions.
export const canDecide = (status: string) => status === "issued" || status === "sent";
export const canConvert = (status: string) =>
  status === "issued" || status === "sent" || status === "accepted";
export const canSend = (status: string) => status !== "draft";

export function QuoteStatusBadge({ status }: { status: string }) {
  const meta = QUOTE_STATUS[status];
  return <StatusBadge status={status} label={meta?.label} className={meta?.className} />;
}
