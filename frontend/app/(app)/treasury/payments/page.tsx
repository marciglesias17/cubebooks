"use client";

// Payments ledger ("Pagos y cobros"): every bank movement, reconciled or not.
// A reconciled movement shows one row per document it settles (with the amount
// applied); a movement without links shows its own amount and bank concept.
// Filterable by date range, direction and reconciliation state.

import { useEffect, useState } from "react";
import { api, qs, type Paged } from "@/lib/api";
import { isIsoDate, useFiltersChanged, useUrlFilters } from "@/lib/use-url-filters";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { DataTable, type Column } from "@/components/app/data-table";
import { DateRangeFilter, FilterBar, SelectFilter } from "@/components/app/filter-bar";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { Pagination } from "@/components/app/pagination";

type PaymentStatus = "matched" | "suggested" | "unmatched" | "excluded";

type Payment = {
  id: string;
  transaction_id: string;
  date: string;
  amount: string;
  currency: string;
  direction: "in" | "out";
  status: PaymentStatus;
  // The link fields are null on movements that have no reconciliation link.
  target_type: string | null;
  target_label: string | null;
  counterparty: string | null;
  description: string | null;
  account_name: string | null;
  matched_by: string | null;
  explanation: string | null;
};

const LIMIT = 50;

const DIRECTION_OPTIONS = [
  { value: "in", label: "Cobros" },
  { value: "out", label: "Pagos" },
];

const STATUS_LABEL: Record<PaymentStatus, string> = {
  matched: "Conciliado",
  suggested: "Sugerido",
  unmatched: "Sin conciliar",
  excluded: "Excluido",
};

const STATUS_CLASS: Record<PaymentStatus, string> = {
  matched: "border-emerald-200 bg-emerald-100 text-emerald-700",
  suggested: "border-amber-200 bg-amber-100 text-amber-700",
  unmatched: "border-zinc-200 bg-zinc-100 text-zinc-700",
  excluded: "border-dashed border-zinc-300 bg-transparent text-muted-foreground",
};

const STATUS_OPTIONS = (Object.keys(STATUS_LABEL) as PaymentStatus[]).map((value) => ({
  value,
  label: STATUS_LABEL[value],
}));

// What the URL may carry for each filter; anything else falls back to the default.
const FILTER_RULES = {
  date_from: isIsoDate,
  date_to: isIsoDate,
  direction: DIRECTION_OPTIONS.map((option) => option.value),
  status: STATUS_OPTIONS.map((option) => option.value),
};

// Non-document targets come back as raw tokens (see treasury.resolve_label).
const TARGET_LABEL: Record<string, string> = {
  transfer: "Transferencia",
  writeoff: "Ajuste",
  bank_fee: "Comisión bancaria",
  fx_difference: "Diferencia de cambio",
  discount: "Descuento",
  rounding: "Redondeo",
};

const MATCHED_BY_LABEL: Record<string, string> = {
  rule: "Regla",
  engine: "Motor",
  ai: "IA",
  manual: "Manual",
  migration: "Migración",
};

/** YYYY-MM-DD as "5 nov" (plus the year when it is not the current one). */
function shortDate(iso: string): string {
  const [year, month, day] = iso.split("-").map(Number);
  if (!year || !month || !day) return iso;
  return new Date(year, month - 1, day).toLocaleDateString("es-ES", {
    day: "numeric",
    month: "short",
    ...(year === new Date().getFullYear() ? {} : { year: "2-digit" }),
  });
}

const DASH = <span className="text-muted-foreground">—</span>;

// Width budget (the content area is the viewport minus sidebar and padding):
// date, amount, state and document always fit; the rest step in as the screen
// grows and are listed in the row's info tooltip until then. The amount carries
// its sign and colour, so the direction is readable while its column is hidden.
// The phone card drops for good what the amount or the status already say
// (direction, who matched it, why).
const COLUMNS: Column<Payment>[] = [
  { key: "date", label: "Fecha", className: "whitespace-nowrap" },
  {
    key: "direction",
    label: "Dirección",
    showFrom: "xl",
    mobile: "hide",
    render: (row) =>
      row.direction === "in" ? (
        <Badge variant="outline" className="border-emerald-200 bg-emerald-100 text-emerald-700">
          Cobro
        </Badge>
      ) : (
        <Badge variant="outline" className="border-red-200 bg-red-100 text-red-700">
          Pago
        </Badge>
      ),
    // Plain text: the badges are styled for a light background.
    tooltip: (row) => (row.direction === "in" ? "Cobro" : "Pago"),
  },
  {
    key: "amount",
    label: "Importe",
    className: "text-right",
    render: (row) =>
      row.direction === "in" ? (
        <Money value={row.amount} currency={row.currency} className="text-emerald-700" />
      ) : (
        // The API reports the amount unsigned; Money paints negatives red.
        // A zero movement stays 0: -0 would print as "-0,00 €".
        <Money value={-Number(row.amount) || 0} currency={row.currency} />
      ),
  },
  {
    key: "status",
    label: "Estado",
    render: (row) => (
      <Badge variant="outline" className={STATUS_CLASS[row.status]}>
        {STATUS_LABEL[row.status] ?? row.status}
      </Badge>
    ),
  },
  {
    // The document when the movement is reconciled against one; otherwise the
    // bank concept, which is what identifies a movement nobody has matched yet.
    key: "target_label",
    label: "Documento o concepto",
    mobile: "title",
    // The one elastic column: it takes whatever width the others leave, so a
    // long concept is only clipped when the screen really has no room for it.
    // (w-full claims the slack; max-w-0 keeps the text from widening the table;
    // truncate is for the header, which is wider than the column at 768 px.)
    className: "w-full max-w-0 truncate",
    render: (row) => {
      if (row.target_label) {
        return (
          <span className="font-medium">
            <LongText
              text={TARGET_LABEL[row.target_label] ?? row.target_label}
              className="max-w-none"
            />
          </span>
        );
      }
      if (row.description) {
        return (
          <span className="text-muted-foreground">
            <LongText text={row.description} className="max-w-none" />
          </span>
        );
      }
      return DASH;
    },
  },
  {
    key: "counterparty",
    label: "Contraparte",
    showFrom: "lg",
    render: (row) =>
      row.counterparty ? (
        <LongText text={row.counterparty} className="max-w-36 xl:max-w-40" />
      ) : (
        DASH
      ),
  },
  {
    key: "account_name",
    label: "Cuenta",
    showFrom: "xl",
    render: (row) =>
      row.account_name ? <LongText text={row.account_name} className="max-w-28" /> : DASH,
  },
  {
    key: "matched_by",
    label: "Origen",
    showFrom: "2xl",
    mobile: "hide",
    render: (row) =>
      row.matched_by ? (
        <Badge variant="outline" className="border-zinc-200 bg-zinc-100 text-zinc-700">
          {MATCHED_BY_LABEL[row.matched_by] ?? row.matched_by}
        </Badge>
      ) : (
        DASH
      ),
    tooltip: (row) =>
      row.matched_by ? (MATCHED_BY_LABEL[row.matched_by] ?? row.matched_by) : "—",
  },
  {
    // Why the link exists; for a reconciled row the bank concept goes here too,
    // since its main cell is taken by the document.
    key: "explanation",
    label: "Detalle",
    showFrom: "2xl",
    mobile: "hide",
    render: (row) => {
      const detail = [row.explanation, row.target_label ? row.description : null]
        .filter(Boolean)
        .join(" · ");
      return detail ? (
        <span className="text-muted-foreground">
          <LongText text={detail} className="max-w-40" />
        </span>
      ) : (
        DASH
      );
    },
  },
];

export default function PaymentsPage() {
  const [items, setItems] = useState<Payment[]>([]);
  const [total, setTotal] = useState(0);
  // Filters live in the URL; the page offset does not.
  const [filters, setFilters] = useUrlFilters(
    { date_from: "", date_to: "", direction: "", status: "" },
    { allowed: FILTER_RULES },
  );
  const [offset, setOffset] = useState(0);
  // Any filter change, also from outside (back/forward, a link to this same
  // page), returns to the first page.
  useFiltersChanged(filters, () => setOffset(0));

  // Every filter change goes back to the first page.
  function patchFilters(patch: Partial<typeof filters>) {
    setFilters(patch);
    setOffset(0);
  }

  // With a single bank account the "Cuenta" line of the phone card repeats the
  // same name on every movement: it only shows when there are several.
  const [accountCount, setAccountCount] = useState<number | null>(null);
  useEffect(() => {
    api<unknown[]>("/banking/accounts")
      .then((accounts) => setAccountCount(accounts.length))
      .catch(console.error);
  }, []);
  const showAccount = accountCount !== null && accountCount > 1;

  // Phone card: two tight lines (three for a reconciled movement) instead of
  // one "label / value" pair per column, which took a quarter of the screen.
  const paymentCard = (row: Payment) => {
    const document = row.target_label
      ? (TARGET_LABEL[row.target_label] ?? row.target_label)
      : null;
    const heading = row.counterparty || row.description || document || "(sin concepto)";
    // The concept goes on the second line only when the first one is the counterparty.
    const concept = row.counterparty ? row.description : null;
    return (
      <div className="space-y-1">
        <div className="flex items-baseline justify-between gap-3">
          <span className="min-w-0 truncate font-medium">{heading}</span>
          <span className="shrink-0 font-semibold">
            {row.direction === "in" ? (
              <Money value={row.amount} currency={row.currency} className="text-emerald-700" />
            ) : (
              <Money value={-Number(row.amount) || 0} currency={row.currency} />
            )}
          </span>
        </div>
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <span className="shrink-0">{shortDate(row.date)}</span>
          {concept && <span className="line-clamp-1 min-w-0 break-all">{concept}</span>}
          {showAccount && row.account_name && (
            <span className="ml-auto max-w-[30%] shrink-0 truncate">{row.account_name}</span>
          )}
        </div>
        {/* "Sin conciliar" is the normal state of a pending movement: only the
            others earn a line, with the document they were matched to. */}
        {row.status !== "unmatched" && (
          <div className="flex items-center justify-between gap-2 pt-0.5">
            <span className="min-w-0 truncate">{document ?? ""}</span>
            <Badge variant="outline" className={cn("shrink-0", STATUS_CLASS[row.status])}>
              {STATUS_LABEL[row.status] ?? row.status}
            </Badge>
          </div>
        )}
      </div>
    );
  };

  // The query that has finished loading; anything else on screen is stale.
  const [settled, setSettled] = useState<string | null>(null);

  const query = qs({
    ...filters,
    limit: LIMIT,
    offset,
  });
  const loading = settled !== query;

  useEffect(() => {
    let cancelled = false;
    api<Paged<Payment>>(`/treasury/payments${query}`)
      .then((r) => {
        if (cancelled) return;
        setItems(r.items);
        setTotal(r.total);
      })
      .catch(console.error)
      .finally(() => {
        if (!cancelled) setSettled(query);
      });
    return () => {
      cancelled = true;
    };
  }, [query]);

  return (
    <div>
      <PageHeader
        title="Pagos y cobros"
        description="Todos los movimientos bancarios, conciliados o no, con su documento cuando lo tienen"
      />

      <FilterBar>
        <DateRangeFilter
          from={filters.date_from}
          to={filters.date_to}
          onChange={(from, to) => patchFilters({ date_from: from, date_to: to })}
        />
        <SelectFilter
          value={filters.direction}
          onChange={(v) => patchFilters({ direction: v })}
          options={DIRECTION_OPTIONS}
          allLabel="Cobros y pagos"
          placeholder="Dirección"
        />
        <SelectFilter
          value={filters.status}
          onChange={(v) => patchFilters({ status: v })}
          options={STATUS_OPTIONS}
          allLabel="Todos los estados"
          placeholder="Estado"
          className="w-44"
        />
      </FilterBar>

      <DataTable
        columns={COLUMNS}
        rows={items}
        mobileCard={paymentCard}
        loading={loading}
        emptyText="Sin movimientos con estos filtros"
      />
      <Pagination total={total} limit={LIMIT} offset={offset} onChange={setOffset} />
    </div>
  );
}
