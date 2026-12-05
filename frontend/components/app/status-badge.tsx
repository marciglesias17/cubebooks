"use client";

// Colored status chip mapping backend status codes to Spanish labels.

import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

type StatusStyle = { label: string; className: string };

const GRAY = "border-zinc-200 bg-zinc-100 text-zinc-700";
const ZINC = "border-zinc-300 bg-zinc-200 text-zinc-600";
const BLUE = "border-blue-200 bg-blue-100 text-blue-700";
const AMBER = "border-amber-200 bg-amber-100 text-amber-800";
const GREEN = "border-emerald-200 bg-emerald-100 text-emerald-700";
const RED = "border-red-200 bg-red-100 text-red-700";

const STATUS_MAP: Record<string, StatusStyle> = {
  draft: { label: "Borrador", className: GRAY },
  issued: { label: "Emitida", className: BLUE },
  sent: { label: "Enviada", className: BLUE },
  partially_paid: { label: "Cobro parcial", className: AMBER },
  paid: { label: "Cobrada", className: GREEN },
  overdue: { label: "Vencido", className: RED },
  voided: { label: "Anulada", className: ZINC },
  pending: { label: "Pendiente", className: AMBER },
  matched_auto: { label: "Conciliado", className: GREEN },
  matched_manual: { label: "Conciliado", className: GREEN },
  suggested: { label: "Sugerido", className: BLUE },
  unmatched: { label: "Sin conciliar", className: GRAY },
  excluded: { label: "Excluido", className: ZINC },
};

export function StatusBadge({
  status,
  label,
  className,
}: {
  status: string;
  /** Override the default Spanish label for this status. */
  label?: string;
  className?: string;
}) {
  const style = STATUS_MAP[status] ?? { label: status, className: GRAY };
  return (
    <Badge variant="outline" className={cn(style.className, className)}>
      {label ?? style.label}
    </Badge>
  );
}
