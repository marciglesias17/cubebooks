"use client";

// Payment-method dropdown backed by the org catalog
// (Configuración → Impuestos y series → Métodos de pago). Documents store the
// method NAME as a plain string, so the item values are the names themselves.

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

type PaymentMethod = {
  id: string;
  name: string;
  kind: string;
  instructions: string | null;
  is_default: boolean;
  active: boolean;
};

// Radix Select items reject empty-string values, so "unspecified" maps to a
// sentinel inside the component and back to "" for the caller.
const NONE = "__none__";

export function PaymentMethodSelect({
  value,
  onChange,
  placeholder = "Sin especificar",
  id,
  className,
}: {
  /** Stored method name; null/"" mean unspecified. */
  value: string | null;
  /** Receives the picked method name, or "" when cleared. */
  onChange: (value: string) => void;
  placeholder?: string;
  id?: string;
  className?: string;
}) {
  const [methods, setMethods] = useState<PaymentMethod[]>([]);

  useEffect(() => {
    api<PaymentMethod[]>("/catalog/payment-methods?active=true")
      .then(setMethods)
      .catch(console.error);
  }, []);

  const current = value ?? "";
  // Legacy free-text values (or archived methods) stay selectable so existing
  // documents don't lose their stored string.
  const isLegacy = current !== "" && !methods.some((m) => m.name === current);

  return (
    <Select
      value={current}
      onValueChange={(v) => onChange(v === NONE ? "" : v)}
    >
      <SelectTrigger id={id} className={className ?? "w-full"}>
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={NONE}>Sin especificar</SelectItem>
        {isLegacy && <SelectItem value={current}>{current}</SelectItem>}
        {methods.map((method) => (
          <SelectItem key={method.id} value={method.name}>
            {method.name}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
