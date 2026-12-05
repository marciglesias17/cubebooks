"use client";

// Formatted currency amount with tabular digits for column alignment.

import { formatMoney } from "@/lib/api";
import { cn } from "@/lib/utils";

export function Money({
  value,
  currency = "EUR",
  className,
}: {
  value: string | number;
  currency?: string;
  className?: string;
}) {
  const amount = Number(value);
  return (
    <span className={cn("tabular-nums", amount < 0 && "text-red-600", className)}>
      {formatMoney(value, currency)}
    </span>
  );
}
