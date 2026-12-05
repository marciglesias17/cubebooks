"use client";

// Bank flows ("Entradas y salidas de banco"): one card per bank account with
// its monthly in/out/net table and period totals. Backed by
// /analytics/commercial/bank-flows.

import { useEffect, useState } from "react";
import { api, formatMoney, qs } from "@/lib/api";
import { isIsoDate, useUrlFilters } from "@/lib/use-url-filters";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { EmptyState } from "@/components/app/empty-state";
import { DateRangeFilter, FilterBar } from "@/components/app/filter-bar";
import { PageHeader } from "@/components/app/page-header";
import { cn } from "@/lib/utils";

type FlowMonth = { month: string; in: string; out: string; net: string };

type FlowAccount = {
  account_id: string;
  name: string;
  currency: string;
  months: FlowMonth[];
  totals: { in: string; out: string; net: string };
};

type BankFlowsReport = { accounts: FlowAccount[] };

/** Net amount, bold and tinted by sign like the taxes summary cards. */
function NetCell({ value, currency }: { value: string; currency: string }) {
  const amount = Number(value);
  return (
    <span
      className={cn(
        "font-semibold tabular-nums",
        amount > 0 && "text-emerald-700",
        amount < 0 && "text-red-600",
      )}
    >
      {formatMoney(value, currency)}
    </span>
  );
}

function AccountCard({ account }: { account: FlowAccount }) {
  // Most recent month first, like every other listing in the app.
  const months = [...account.months].reverse();
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm font-semibold">{account.name}</CardTitle>
        <p className="text-xs text-muted-foreground">{account.currency}</p>
      </CardHeader>
      <CardContent>
        {months.length === 0 ? (
          <p className="py-6 text-center text-sm text-muted-foreground">
            Sin movimientos en el periodo
          </p>
        ) : (
          <div className="overflow-hidden rounded-lg border">
            <Table className="text-sm">
              <TableHeader>
                <TableRow className="bg-muted/50 hover:bg-muted/50">
                  <TableHead className="h-9 text-xs font-medium text-muted-foreground">
                    Mes
                  </TableHead>
                  <TableHead className="h-9 text-right text-xs font-medium text-muted-foreground">
                    Entradas
                  </TableHead>
                  <TableHead className="h-9 text-right text-xs font-medium text-muted-foreground">
                    Salidas
                  </TableHead>
                  <TableHead className="h-9 text-right text-xs font-medium text-muted-foreground">
                    Neto
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {months.map((row) => (
                  <TableRow key={row.month}>
                    <TableCell className="py-2">{row.month}</TableCell>
                    <TableCell className="py-2 text-right tabular-nums text-emerald-700">
                      {formatMoney(row.in, account.currency)}
                    </TableCell>
                    <TableCell className="py-2 text-right tabular-nums text-red-600">
                      {formatMoney(row.out, account.currency)}
                    </TableCell>
                    <TableCell className="py-2 text-right">
                      <NetCell value={row.net} currency={account.currency} />
                    </TableCell>
                  </TableRow>
                ))}
                {/* Period totals for the account */}
                <TableRow className="bg-muted/50 font-medium hover:bg-muted/50">
                  <TableCell className="py-2">Total</TableCell>
                  <TableCell className="py-2 text-right tabular-nums text-emerald-700">
                    {formatMoney(account.totals.in, account.currency)}
                  </TableCell>
                  <TableCell className="py-2 text-right tabular-nums text-red-600">
                    {formatMoney(account.totals.out, account.currency)}
                  </TableCell>
                  <TableCell className="py-2 text-right">
                    <NetCell value={account.totals.net} currency={account.currency} />
                  </TableCell>
                </TableRow>
              </TableBody>
            </Table>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

const currentYear = new Date().getFullYear();

// What the URL may carry for each filter; anything else falls back to the default.
const FILTER_RULES = { date_from: isIsoDate, date_to: isIsoDate };

export default function BankFlowsPage() {
  // The period lives in the URL; without parameters it is the current year.
  const [filters, setFilters] = useUrlFilters(
    { date_from: `${currentYear}-01-01`, date_to: `${currentYear}-12-31` },
    { allowed: FILTER_RULES },
  );
  const from = filters.date_from;
  const to = filters.date_to;
  // Keep the fetched report tagged with the range it answers, so loading
  // states derive from a key comparison instead of extra setState calls.
  const [result, setResult] = useState<{ key: string; report: BankFlowsReport } | null>(null);

  useEffect(() => {
    let cancelled = false;
    const key = `${from}|${to}`;
    api<BankFlowsReport>(`/analytics/commercial/bank-flows${qs({ date_from: from, date_to: to })}`)
      .then((report) => {
        if (!cancelled) setResult({ key, report });
      })
      .catch(console.error);
    return () => {
      cancelled = true;
    };
  }, [from, to]);

  const report = result?.report ?? null;
  const initialLoading = result === null;
  const refetching = result !== null && result.key !== `${from}|${to}`;

  return (
    <div>
      <PageHeader
        title="Banco"
        description="Entradas y salidas mensuales por cuenta bancaria"
        backHref="/analytics"
      />

      <FilterBar>
        <DateRangeFilter
          from={from}
          to={to}
          onChange={(date_from, date_to) => setFilters({ date_from, date_to })}
        />
      </FilterBar>

      {/* Dim (not skeleton-flash) while refetching so the layout holds still.
          Cards go two-up only from xl: at lg half the content area is too
          narrow for a month plus three amounts, and every column matters. */}
      <div className={cn("transition-opacity", refetching && "opacity-60")}>
        {initialLoading ? (
          <div className="grid items-start gap-4 xl:grid-cols-2">
            <Skeleton className="h-64 w-full rounded-lg" />
            <Skeleton className="h-64 w-full rounded-lg" />
          </div>
        ) : report && report.accounts.length > 0 ? (
          <div className="grid items-start gap-4 xl:grid-cols-2">
            {report.accounts.map((account) => (
              <AccountCard key={account.account_id} account={account} />
            ))}
          </div>
        ) : (
          <EmptyState
            title="Sin cuentas bancarias"
            description="Añade una cuenta en Tesorería para ver sus entradas y salidas mensuales."
          />
        )}
      </div>
    </div>
  );
}
