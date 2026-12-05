"use client";

// Shared types and small building blocks for the accounting pages
// (journal, ledger, chart of accounts).

import { useEffect, useState } from "react";
import { Check, ChevronsUpDown } from "lucide-react";
import { api } from "@/lib/api";
import { Money } from "@/components/app/money";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { ScrollArea } from "@/components/ui/scroll-area";
import { cn } from "@/lib/utils";

// --- Types -------------------------------------------------------------------

export type AccountKind = "asset" | "liability" | "equity" | "income" | "expense";

export type Account = {
  id: string;
  code: string;
  name: string;
  kind: AccountKind;
  is_active: boolean;
};

// --- Account kind labels & badge ----------------------------------------------

export const KIND_LABELS: Record<AccountKind, string> = {
  asset: "Activo",
  liability: "Pasivo",
  equity: "Patrimonio",
  income: "Ingreso",
  expense: "Gasto",
};

const KIND_STYLES: Record<AccountKind, string> = {
  asset: "border-blue-200 bg-blue-100 text-blue-700",
  liability: "border-amber-200 bg-amber-100 text-amber-800",
  equity: "border-violet-200 bg-violet-100 text-violet-700",
  income: "border-emerald-200 bg-emerald-100 text-emerald-700",
  expense: "border-red-200 bg-red-100 text-red-700",
};

export function KindBadge({ kind }: { kind: AccountKind }) {
  return (
    <Badge variant="outline" className={KIND_STYLES[kind]}>
      {KIND_LABELS[kind]}
    </Badge>
  );
}

// --- Formatting helpers --------------------------------------------------------

/** Render ISO date (YYYY-MM-DD) as DD/MM/YYYY without timezone surprises. */
export function formatDate(iso: string): string {
  const [year, month, day] = iso.split("-");
  return `${day}/${month}/${year}`;
}

/** Debit/credit cell: formatted amount, or a muted dash when zero. */
export function Amount({ value }: { value: string | number }) {
  if (Number(value) === 0) return <span className="text-muted-foreground/60">—</span>;
  return <Money value={value} />;
}

// --- Data hook -----------------------------------------------------------------

/** Fetch the chart of accounts once (ordered by code on the backend). */
export function useAccounts() {
  const [accounts, setAccounts] = useState<Account[]>([]);
  useEffect(() => {
    api<Account[]>("/accounting/accounts").then(setAccounts).catch(console.error);
  }, []);
  return accounts;
}

// --- Searchable account select ---------------------------------------------------

export function AccountCombobox({
  accounts,
  value,
  onChange,
  placeholder = "Selecciona cuenta",
  className,
}: {
  accounts: Account[];
  /** Selected account code ("" for none). */
  value: string;
  onChange: (code: string) => void;
  placeholder?: string;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");

  const selected = accounts.find((account) => account.code === value);
  const needle = query.trim().toLowerCase();
  const filtered = needle
    ? accounts.filter(
        (account) =>
          account.code.toLowerCase().includes(needle) ||
          account.name.toLowerCase().includes(needle),
      )
    : accounts;

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) setQuery("");
      }}
    >
      <PopoverTrigger asChild>
        <Button
          variant="outline"
          role="combobox"
          aria-expanded={open}
          className={cn("h-9 w-72 justify-between bg-card font-normal", className)}
        >
          {selected ? (
            <span className="truncate">
              <span className="font-mono text-xs">{selected.code}</span>
              {" · "}
              {selected.name}
            </span>
          ) : (
            <span className="text-muted-foreground">{placeholder}</span>
          )}
          <ChevronsUpDown className="size-4 shrink-0 opacity-50" />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-80 gap-0 p-0">
        <div className="border-b p-2">
          <Input
            autoFocus
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Buscar por código o nombre…"
            className="h-8"
          />
        </div>
        <ScrollArea className="h-64">
          <div className="p-1">
            {filtered.length === 0 && (
              <div className="px-2 py-6 text-center text-sm text-muted-foreground">
                Sin coincidencias
              </div>
            )}
            {filtered.map((account) => (
              <button
                key={account.id}
                type="button"
                onClick={() => {
                  onChange(account.code);
                  setOpen(false);
                  setQuery("");
                }}
                className={cn(
                  "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-muted",
                  value === account.code && "bg-muted",
                )}
              >
                <Check
                  className={cn("size-4 shrink-0", value === account.code ? "opacity-100" : "opacity-0")}
                />
                <span className="font-mono text-xs">{account.code}</span>
                <span className="truncate">{account.name}</span>
                {!account.is_active && (
                  <span className="ml-auto text-xs text-muted-foreground">inactiva</span>
                )}
              </button>
            ))}
          </div>
        </ScrollArea>
      </PopoverContent>
    </Popover>
  );
}
