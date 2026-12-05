"use client";

// Balance de situación at a date: Activo vs Pasivo + Patrimonio neto side by
// side, plus the accounting identity check (Activo = Pasivo + PN).

import { useEffect, useState } from "react";
import { api, formatMoney, qs } from "@/lib/api";
import { isIsoDate, useUrlFilters } from "@/lib/use-url-filters";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { DataTable, type Column } from "@/components/app/data-table";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { cn } from "@/lib/utils";

type BalanceRow = { code: string | null; name: string; balance: string };
type BalanceSection = { rows: BalanceRow[]; total: string };
type BalanceSheet = {
  date: string;
  activo: BalanceSection;
  pasivo: BalanceSection;
  patrimonio: BalanceSection;
};

/** Format a date as YYYY-MM-DD in local time. */
function isoDate(d: Date): string {
  const month = `${d.getMonth() + 1}`.padStart(2, "0");
  const day = `${d.getDate()}`.padStart(2, "0");
  return `${d.getFullYear()}-${month}-${day}`;
}

/** Whole cents, to compare Decimal strings without float noise. */
const cents = (value: string) => Math.round(Number(value) * 100);

// Three columns, all essential, so nothing hides: the account name is capped
// instead. Sections stack below lg and sit two-up from lg, which makes lg the
// tightest width (half of the content area), hence the dip in the cap there.
const columns: Column<BalanceRow>[] = [
  {
    key: "code",
    label: "Cuenta",
    className: "w-20 font-mono text-xs text-muted-foreground",
    render: (row) => row.code ?? "—",
  },
  {
    key: "name",
    label: "Nombre",
    render: (row) => (
      <LongText text={row.name} className="max-w-64 lg:max-w-32 xl:max-w-56 2xl:max-w-80" />
    ),
  },
  {
    key: "balance",
    label: "Importe",
    className: "text-right",
    render: (row) => <Money value={row.balance} />,
  },
];

function SectionTable({
  title,
  section,
  loading,
}: {
  title: string;
  section: BalanceSection | null;
  loading: boolean;
}) {
  return (
    <div>
      <h2 className="mb-2 text-sm font-semibold">{title}</h2>
      <DataTable
        columns={columns}
        rows={section?.rows ?? []}
        loading={loading}
        emptyText="Sin saldos"
        footer={
          section && (
            <div className="flex items-center justify-between">
              <span>Total {title.toLowerCase()}</span>
              <Money value={section.total} />
            </div>
          )
        }
      />
    </div>
  );
}

// What the URL may carry; anything else falls back to today.
const FILTER_RULES = { date: isIsoDate };

export default function BalancePage() {
  // The balance date lives in the URL; without a parameter (or with an empty
  // one typed by hand) it is today.
  const today = isoDate(new Date());
  const [filters, setFilters] = useUrlFilters({ date: today }, { allowed: FILTER_RULES });
  const asOf = filters.date || today;
  // The input keeps its own text: a date input reports "" while a segment is
  // being edited, and that transient value must reach neither the URL nor the
  // request. It follows the URL again whenever the date changes from outside.
  const [text, setText] = useState(asOf);
  const [syncedDate, setSyncedDate] = useState(asOf);
  if (syncedDate !== asOf) {
    setSyncedDate(asOf);
    setText(asOf);
  }
  // Fetched sheet tagged with its date so loading/refetch states derive from
  // a key comparison instead of extra setState calls.
  const [result, setResult] = useState<{ key: string; sheet: BalanceSheet } | null>(null);

  useEffect(() => {
    let cancelled = false;
    api<BalanceSheet>(`/analytics/finance/balance${qs({ date: asOf })}`)
      .then((sheet) => {
        if (!cancelled) setResult({ key: asOf, sheet });
      })
      .catch(console.error);
    return () => {
      cancelled = true;
    };
  }, [asOf]);

  const sheet = result?.sheet ?? null;
  const initialLoading = result === null;
  const refetching = result !== null && result.key !== asOf;

  const liabilitiesPlusEquity = sheet
    ? cents(sheet.pasivo.total) + cents(sheet.patrimonio.total)
    : 0;
  const difference = sheet ? cents(sheet.activo.total) - liabilitiesPlusEquity : 0;
  const balanced = difference === 0;

  return (
    <div>
      <PageHeader
        title="Balance de situación"
        description="Activo, pasivo y patrimonio neto a una fecha"
        backHref="/analytics"
        actions={
          <Input
            type="date"
            aria-label="Fecha del balance"
            value={text}
            onChange={(e) => {
              const value = e.target.value;
              setText(value);
              if (isIsoDate(value)) setFilters({ date: value });
            }}
            className="h-9 w-36 bg-card"
          />
        }
      />

      <div className={cn("transition-opacity", refetching && "opacity-60")}>
        <div className="grid items-start gap-4 lg:grid-cols-2">
          <SectionTable title="Activo" section={sheet?.activo ?? null} loading={initialLoading} />
          <div className="space-y-4">
            <SectionTable
              title="Pasivo"
              section={sheet?.pasivo ?? null}
              loading={initialLoading}
            />
            <SectionTable
              title="Patrimonio neto"
              section={sheet?.patrimonio ?? null}
              loading={initialLoading}
            />
          </div>
        </div>

        {/* Accounting identity check */}
        {sheet && (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-card px-4 py-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">Activo = Pasivo + Patrimonio neto</span>
              {balanced ? (
                <Badge
                  variant="outline"
                  className="border-emerald-200 bg-emerald-100 text-emerald-700"
                >
                  Cuadrado
                </Badge>
              ) : (
                <Badge variant="outline" className="border-red-200 bg-red-100 text-red-700">
                  Descuadre de {formatMoney(difference / 100)}
                </Badge>
              )}
            </div>
            <span className="tabular-nums text-muted-foreground">
              {formatMoney(sheet.activo.total)} = {formatMoney(liabilitiesPlusEquity / 100)}
            </span>
          </div>
        )}
      </div>
    </div>
  );
}
