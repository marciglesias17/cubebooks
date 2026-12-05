"use client";

// Libro mayor: per-account statement with opening balance, running balance
// and closing summary for a date range.

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, ApiError, qs } from "@/lib/api";
import { isIsoDate, useUrlFilters } from "@/lib/use-url-filters";
import { DateRangeFilter, FilterBar } from "@/components/app/filter-bar";
import { DataTable, type Column } from "@/components/app/data-table";
import { EmptyState } from "@/components/app/empty-state";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { StatCard } from "@/components/app/stat-card";
import {
  AccountCombobox,
  Amount,
  formatDate,
  KindBadge,
  useAccounts,
  type AccountKind,
} from "../shared";

// --- Types ---------------------------------------------------------------------

type LedgerItem = {
  entry_date: string;
  entry_number: number;
  description: string | null;
  debit: string;
  credit: string;
  balance: string;
};

type Ledger = {
  account: { code: string; name: string; kind: AccountKind };
  opening_balance: string;
  items: LedgerItem[];
  sum_debit: string;
  sum_credit: string;
  closing_balance: string;
};

// Date, concept and running balance always stay. On narrow desktops the
// debit/credit columns (lg) and the entry number (xl) move into the date's info
// tooltip, and long concepts are clipped to one line.
const COLUMNS: Column<LedgerItem>[] = [
  {
    key: "entry_date",
    label: "Fecha",
    className: "w-28 tabular-nums",
    render: (row) => formatDate(row.entry_date),
  },
  {
    key: "entry_number",
    label: "Asiento",
    className: "w-24 tabular-nums",
    showFrom: "xl",
    render: (row) => `Nº ${row.entry_number}`,
  },
  {
    key: "description",
    label: "Concepto",
    render: (row) =>
      row.description ? (
        <LongText
          text={row.description}
          className="max-w-44 lg:max-w-48 xl:max-w-96 2xl:max-w-2xl"
        />
      ) : (
        "—"
      ),
  },
  {
    key: "debit",
    label: "Debe",
    className: "w-32 text-right",
    showFrom: "lg",
    render: (row) => <Amount value={row.debit} />,
  },
  {
    key: "credit",
    label: "Haber",
    className: "w-32 text-right",
    showFrom: "lg",
    render: (row) => <Amount value={row.credit} />,
  },
  {
    key: "balance",
    label: "Saldo",
    className: "w-32 text-right font-medium",
    render: (row) => <Money value={row.balance} />,
  },
];

// What the URL may carry for each filter; anything else falls back to the
// default. Accounts load later, so the code is checked by shape here and
// against the chart of accounts once it is there.
const FILTER_RULES = {
  account_code: (value: string) => /^[\w.-]{1,32}$/.test(value),
  date_from: isIsoDate,
  date_to: isIsoDate,
};

// --- Page ------------------------------------------------------------------------

export default function LedgerPage() {
  const accounts = useAccounts();
  // The selected account and the date range live in the URL.
  const [filters, setFilters] = useUrlFilters(
    { account_code: "", date_from: "", date_to: "" },
    { allowed: FILTER_RULES },
  );
  const accountCode = filters.account_code;
  const dateFrom = filters.date_from;
  const dateTo = filters.date_to;
  const [ledger, setLedger] = useState<Ledger | null>(null);

  const fetchLedger = useCallback(() => {
    if (!accountCode) return;
    return api<Ledger>(
      `/accounting/ledger${qs({ account_code: accountCode, date_from: dateFrom, date_to: dateTo })}`,
    )
      .then(setLedger)
      .catch((err) => toast.error(err instanceof ApiError ? err.message : "Error cargando el mayor"));
  }, [accountCode, dateFrom, dateTo]);
  const { loading: fetching } = useLoad(fetchLedger);
  // Nothing is fetched without an account, so nothing is loading either.
  const loading = fetching && Boolean(accountCode);

  // A link to an account that is not in the chart (deleted, renumbered) goes
  // back to "no account" instead of leaving an empty statement.
  useEffect(() => {
    if (accounts.length === 0 || !accountCode) return;
    if (!accounts.some((account) => account.code === accountCode)) {
      setFilters({ account_code: "" });
    }
  }, [accounts, accountCode, setFilters]);

  return (
    <div>
      <PageHeader title="Libro mayor" description="Extracto de movimientos por cuenta" />

      <FilterBar>
        <AccountCombobox
          accounts={accounts}
          value={accountCode}
          onChange={(account_code) => setFilters({ account_code })}
          placeholder="Selecciona cuenta…"
        />
        <DateRangeFilter
          from={dateFrom}
          to={dateTo}
          onChange={(date_from, date_to) => setFilters({ date_from, date_to })}
        />
      </FilterBar>

      {!accountCode && (
        <EmptyState
          title="Selecciona una cuenta"
          description="Elige una cuenta del plan contable para ver su extracto de movimientos."
        />
      )}

      {accountCode && (
        <div className="space-y-4">
          {ledger && (
            <div className="flex items-center gap-2 text-sm">
              <span className="font-mono text-xs">{ledger.account.code}</span>
              <span className="font-semibold">{ledger.account.name}</span>
              <KindBadge kind={ledger.account.kind} />
            </div>
          )}

          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <StatCard
              title="Saldo inicial"
              value={<Money value={ledger?.opening_balance ?? 0} />}
              hint={dateFrom ? `Antes del ${formatDate(dateFrom)}` : "Desde el origen"}
            />
            <StatCard title="Total debe" value={<Money value={ledger?.sum_debit ?? 0} />} />
            <StatCard title="Total haber" value={<Money value={ledger?.sum_credit ?? 0} />} />
            <StatCard
              title="Saldo final"
              value={<Money value={ledger?.closing_balance ?? 0} />}
            />
          </div>

          <DataTable
            columns={COLUMNS}
            rows={ledger?.items ?? []}
            loading={loading}
            emptyText="Sin movimientos en el periodo"
            footer={
              ledger && (
                <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
                  <span>{ledger.items.length} movimientos</span>
                  <span className="tabular-nums">
                    Debe <Money value={ledger.sum_debit} /> · Haber{" "}
                    <Money value={ledger.sum_credit} /> · Saldo final{" "}
                    <Money value={ledger.closing_balance} />
                  </span>
                </div>
              )
            }
          />
        </div>
      )}
    </div>
  );
}
