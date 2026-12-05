"use client";

// Home dashboard. Branches on the active organization kind: business keeps
// the invoicing KPI view; personal leads with spending over bank movements.

import { useEffect, useState } from "react";
import { useUrlFilters } from "@/lib/use-url-filters";
import Link from "next/link";
import { ChevronRight, FileSearch, Landmark, Link2 } from "lucide-react";
import { api, formatMoney, qs } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { CashflowChart, type CashflowMonth } from "@/components/app/cashflow-chart";
import { ROLLING_PERIODS, cashflowRange, rollingPeriod } from "@/components/app/filter-bar";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { SpendingChart, type SpendingCategory } from "@/components/app/spending-chart";
import { StatCard } from "@/components/app/stat-card";

type Me = { active_organization_kind: "business" | "personal" | null };

type Dashboard = {
  receivable_total: string;
  payable_total: string;
  month_income: string;
  month_expenses: string;
  pending_review_count: number;
  unmatched_transactions: number;
  accounts: { id: string; name: string; currency: string; balance: string }[];
};

type Account = Dashboard["accounts"][number];

type SpendingReport = {
  by_category: SpendingCategory[];
  monthly: { month: string; in: string; out: string }[];
  subscriptions: {
    counterparty_name: string;
    amount: string;
    occurrences: number;
    last_date: string;
  }[];
};

/** Format a date as YYYY-MM-DD in local time. */
function isoDate(d: Date): string {
  const month = `${d.getMonth() + 1}`.padStart(2, "0");
  const day = `${d.getDate()}`.padStart(2, "0");
  return `${d.getFullYear()}-${month}-${day}`;
}

// One clickable row inside the "Pendiente de ti" card.
function PendingRow({
  href,
  icon,
  label,
  count,
}: {
  href: string;
  icon: React.ReactNode;
  label: string;
  count: number;
}) {
  return (
    <Link
      href={href}
      className="flex items-center justify-between rounded-md px-3 py-2.5 transition-colors hover:bg-muted"
    >
      <span className="flex items-center gap-2.5 text-sm">
        {icon}
        {label}
      </span>
      <span className="flex items-center gap-1.5">
        <Badge variant={count > 0 ? "default" : "secondary"} className="tabular-nums">
          {count}
        </Badge>
        <ChevronRight className="size-4 text-muted-foreground" />
      </span>
    </Link>
  );
}

// Bank account balances; null accounts = still loading.
function AccountsCard({ accounts }: { accounts: Account[] | null }) {
  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between pb-2">
        <CardTitle className="text-sm font-semibold">Cuentas</CardTitle>
        <Link
          href="/treasury"
          className="-m-2 p-2 text-xs text-muted-foreground transition-colors hover:text-foreground"
        >
          Ver tesorería
        </Link>
      </CardHeader>
      <CardContent>
        {accounts ? (
          accounts.length > 0 ? (
            <div className="divide-y">
              {accounts.map((account) => (
                <div
                  key={account.id}
                  className="flex min-w-0 items-center justify-between py-2 text-sm"
                >
                  <span className="flex min-w-0 items-center gap-2.5">
                    <Landmark className="size-4 shrink-0 text-muted-foreground" />
                    <span className="truncate">{account.name}</span>
                  </span>
                  <Money
                    value={account.balance}
                    currency={account.currency}
                    className="shrink-0 font-medium"
                  />
                </div>
              ))}
            </div>
          ) : (
            <p className="py-4 text-center text-sm text-muted-foreground">
              Sin cuentas bancarias
            </p>
          )
        ) : (
          <Skeleton className="h-20 w-full" />
        )}
      </CardContent>
    </Card>
  );
}

// Compact totals strip shown between the cashflow card header and its chart.
// Lighter inline take on the StatCard block: same bordered look, no link/height.
function CashflowSummary({ months }: { months: CashflowMonth[] | null }) {
  if (!months) {
    return (
      <div className="mb-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
        {Array.from({ length: 4 }).map((_, i) => (
          <Skeleton key={i} className="h-14 rounded-lg" />
        ))}
      </div>
    );
  }
  const inflow = months.reduce((sum, m) => sum + Number(m.inflow), 0);
  const outflow = months.reduce((sum, m) => sum + Number(m.outflow), 0);
  const net = inflow - outflow;
  const finalBalance = Number(months[months.length - 1]?.balance_end ?? 0);
  const items = [
    { label: "Entradas", value: formatMoney(inflow), className: "text-emerald-700" },
    { label: "Salidas", value: formatMoney(outflow), className: "text-red-700" },
    {
      label: "Neto",
      value: formatMoney(net),
      className: net >= 0 ? "font-bold text-emerald-700" : "font-bold text-red-700",
    },
    { label: "Saldo final", value: formatMoney(finalBalance), className: "" },
  ];
  return (
    <div className="mb-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
      {items.map((item) => (
        <div key={item.label} className="min-w-0 rounded-lg border px-3 py-2">
          <div className="text-xs font-medium text-muted-foreground">{item.label}</div>
          <div className={`mt-0.5 truncate text-sm font-semibold tabular-nums ${item.className}`}>
            {item.value}
          </div>
        </div>
      ))}
    </div>
  );
}

// Years offered by the period selector: the current one and the three before.
function periodYears(): string[] {
  const current = new Date().getFullYear();
  return Array.from({ length: 4 }, (_, i) => String(current - i));
}

// What the URL may carry as period: a rolling window or one of the offered
// years; anything else falls back to the last 12 months.
const FILTER_RULES = {
  period: (value: string) => rollingPeriod(value) !== null || periodYears().includes(value),
};

// --- Business dashboard (unchanged behaviour) --------------------------------

function BusinessDashboard() {
  const [data, setData] = useState<Dashboard | null>(null);
  const [cashflow, setCashflow] = useState<CashflowMonth[] | null>(null);
  // Page-level period: drives the KPI income/expense cards AND the chart.
  // It lives in the URL (?period=24m, ?period=2025); the default is left out.
  const [{ period }, setFilters] = useUrlFilters({ period: "12m" }, { allowed: FILTER_RULES });
  // Totals of a calendar year, tagged with the period they belong to: they only
  // count while that period is selected, so there is nothing to reset in an effect.
  const [yearTotals, setYearTotals] = useState<{
    period: string;
    income: string;
    expenses: string;
  } | null>(null);
  const yearStats = yearTotals?.period === period ? yearTotals : null;

  useEffect(() => {
    // Treasury summary computes live balances (reports/dashboard caches them),
    // so merge its accounts into the dashboard payload.
    Promise.all([
      api<Dashboard>("/reports/dashboard"),
      api<{ accounts: Dashboard["accounts"] }>("/treasury/summary"),
    ])
      .then(([dashboard, summary]) =>
        setData({ ...dashboard, accounts: summary.accounts }),
      )
      .catch(console.error);
    api<{ months: CashflowMonth[] }>(`/treasury/cashflow?${cashflowRange(period)}`)
      .then((res) => setCashflow(res.months))
      .catch(console.error);
    if (!rollingPeriod(period)) {
      // Set-wide sums come from the list endpoints regardless of page size
      const window = `date_from=${period}-01-01&date_to=${period}-12-31&limit=1`;
      Promise.all([
        api<{ sum_total: string }>(`/invoices?${window}`),
        api<{ sum_total: string }>(`/expenses?${window}`),
      ])
        .then(([inv, exp]) =>
          setYearTotals({ period, income: inv.sum_total, expenses: exp.sum_total }),
        )
        .catch(console.error);
    }
  }, [period]);

  return (
    <div>
      <PageHeader
        title="Inicio"
        description="Resumen de tu negocio"
        actions={
          <Select value={period} onValueChange={(value) => setFilters({ period: value })}>
            <SelectTrigger className="h-9 w-40 bg-card" aria-label="Periodo">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {ROLLING_PERIODS.map((p) => (
                <SelectItem key={p.value} value={p.value}>
                  {p.label}
                </SelectItem>
              ))}
              {periodYears().map((year) => (
                <SelectItem key={year} value={year}>
                  {year}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        }
      />

      {/* KPI row */}
      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        {data ? (
          <>
            <StatCard
              title="Por cobrar"
              value={formatMoney(data.receivable_total)}
              hint="Facturas abiertas"
              href="/invoices"
            />
            <StatCard
              title="Por pagar"
              value={formatMoney(data.payable_total)}
              hint="Gastos pendientes"
              href="/purchases"
            />
            {rollingPeriod(period) ? (
              <>
                <StatCard title="Ingresos del mes" value={formatMoney(data.month_income)} />
                <StatCard title="Gastos del mes" value={formatMoney(data.month_expenses)} />
              </>
            ) : (
              <>
                <StatCard
                  title={`Ingresos ${period}`}
                  value={yearStats ? formatMoney(yearStats.income) : "…"}
                  href={`/invoices?date_from=${period}-01-01&date_to=${period}-12-31`}
                />
                <StatCard
                  title={`Gastos ${period}`}
                  value={yearStats ? formatMoney(yearStats.expenses) : "…"}
                  href={`/purchases?date_from=${period}-01-01&date_to=${period}-12-31`}
                />
              </>
            )}
          </>
        ) : (
          Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-[84px] rounded-xl" />
          ))
        )}
      </div>

      {/* Cashflow chart */}
      <Card className="mt-4">
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-semibold">
            Cashflow · {rollingPeriod(period)?.label.toLowerCase() ?? period}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <CashflowSummary months={cashflow} />
          {cashflow ? (
            <CashflowChart months={cashflow} />
          ) : (
            <Skeleton className="h-72 w-full rounded-lg" />
          )}
        </CardContent>
      </Card>

      {/* Pending work + account balances */}
      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm font-semibold">Pendiente de ti</CardTitle>
          </CardHeader>
          <CardContent className="px-3">
            {data ? (
              <div className="space-y-0.5">
                <PendingRow
                  href="/purchases/scanner"
                  icon={<FileSearch className="size-4 text-muted-foreground" />}
                  label="Documentos por revisar"
                  count={data.pending_review_count}
                />
                <PendingRow
                  href="/recon"
                  icon={<Link2 className="size-4 text-muted-foreground" />}
                  label="Movimientos sin conciliar"
                  count={data.unmatched_transactions}
                />
              </div>
            ) : (
              <Skeleton className="h-20 w-full" />
            )}
          </CardContent>
        </Card>

        <AccountsCard accounts={data ? data.accounts : null} />
      </div>
    </div>
  );
}

// --- Personal dashboard -------------------------------------------------------

function PersonalDashboard() {
  const [month, setMonth] = useState<SpendingReport | null>(null);
  const [recent, setRecent] = useState<SpendingReport | null>(null);
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [uncategorized, setUncategorized] = useState<number | null>(null);
  const [cashflow, setCashflow] = useState<CashflowMonth[] | null>(null);
  const [cashflowYear] = useState<string>("12m");

  useEffect(() => {
    const now = new Date();
    const monthFrom = isoDate(new Date(now.getFullYear(), now.getMonth(), 1));
    const monthTo = isoDate(new Date(now.getFullYear(), now.getMonth() + 1, 0));
    // Subscription detection needs repeats across months, so it gets a
    // 12-month window instead of the current-month range.
    const windowFrom = isoDate(new Date(now.getFullYear(), now.getMonth() - 11, 1));

    api<SpendingReport>(`/reports/spending${qs({ date_from: monthFrom, date_to: monthTo })}`)
      .then(setMonth)
      .catch(console.error);
    api<SpendingReport>(`/reports/spending${qs({ date_from: windowFrom })}`)
      .then(setRecent)
      .catch(console.error);
    api<{ accounts: Account[] }>("/treasury/summary")
      .then((res) => setAccounts(res.accounts))
      .catch(console.error);
    // The API has no "category is null" filter, so count client-side over the
    // month's movements (the 500-row cap is plenty for a personal account).
    api<{ items: { category_id: string | null }[] }>(
      `/banking/transactions${qs({ date_from: monthFrom, date_to: monthTo, limit: 500 })}`,
    )
      .then((page) => setUncategorized(page.items.filter((tx) => !tx.category_id).length))
      .catch(console.error);
    const range = cashflowYear === "12m" ? "months=12" : `year=${cashflowYear}`;
    api<{ months: CashflowMonth[] }>(`/treasury/cashflow?${range}`)
      .then((res) => setCashflow(res.months))
      .catch(console.error);
  }, [cashflowYear]);

  // Range of the "Sin categorizar" link (the current month, as counted above).
  const today = new Date();
  const uncategorizedFrom = isoDate(new Date(today.getFullYear(), today.getMonth(), 1));
  const uncategorizedTo = isoDate(new Date(today.getFullYear(), today.getMonth() + 1, 0));

  // The monthly series always covers the last 12 months, ending today.
  const monthKey = isoDate(new Date()).slice(0, 7);
  const thisMonth = month?.monthly.find((m) => m.month === monthKey);
  const totalBalance = accounts?.reduce((sum, a) => sum + Number(a.balance), 0);

  return (
    <div>
      <PageHeader title="Inicio" description="Resumen de tus finanzas" />

      {/* KPI row */}
      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        {month && accounts && uncategorized !== null ? (
          <>
            <StatCard title="Gasto del mes" value={formatMoney(thisMonth?.out ?? 0)} />
            <StatCard title="Ingresos del mes" value={formatMoney(thisMonth?.in ?? 0)} />
            <StatCard
              title="Saldo total cuentas"
              value={formatMoney(totalBalance ?? 0)}
              hint={`${accounts.length} ${accounts.length === 1 ? "cuenta" : "cuentas"}`}
            />
            <StatCard
              title="Sin categorizar"
              value={uncategorized}
              hint="Movimientos de este mes"
              // Same set the figure counts: this month, no category.
              href={`/banking${qs({
                category_id: "none",
                date_from: uncategorizedFrom,
                date_to: uncategorizedTo,
              })}`}
            />
          </>
        ) : (
          Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-[84px] rounded-xl" />
          ))
        )}
      </div>

      {/* Spending by category, current month */}
      <Card className="mt-4">
        <CardHeader className="flex flex-row items-center justify-between pb-2">
          <CardTitle className="text-sm font-semibold">Gasto por categoría · este mes</CardTitle>
          <Link
            href="/reports/spending"
            className="-m-2 p-2 text-xs text-muted-foreground transition-colors hover:text-foreground"
          >
            Ver informe
          </Link>
        </CardHeader>
        <CardContent>
          {month ? (
            <SpendingChart categories={month.by_category} />
          ) : (
            <Skeleton className="h-64 w-full rounded-lg" />
          )}
        </CardContent>
      </Card>

      {/* Cashflow chart */}
      <Card className="mt-4">
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-semibold">
            Cashflow · últimos 12 meses
          </CardTitle>
        </CardHeader>
        <CardContent>
          <CashflowSummary months={cashflow} />
          {cashflow ? (
            <CashflowChart months={cashflow} />
          ) : (
            <Skeleton className="h-72 w-full rounded-lg" />
          )}
        </CardContent>
      </Card>

      {/* Detected subscriptions + account balances */}
      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between pb-2">
            <CardTitle className="text-sm font-semibold">Suscripciones detectadas</CardTitle>
            <Link
              href="/reports/spending"
              className="-m-2 p-2 text-xs text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
            >
              Ver todas
            </Link>
          </CardHeader>
          <CardContent>
            {recent ? (
              recent.subscriptions.length > 0 ? (
                <div className="divide-y">
                  {recent.subscriptions.slice(0, 6).map((sub) => (
                    <div
                      key={`${sub.counterparty_name}-${sub.amount}`}
                      className="flex items-center justify-between py-2 text-sm"
                    >
                      <span className="truncate pr-3">{sub.counterparty_name}</span>
                      <span className="flex shrink-0 items-baseline gap-2">
                        <Money value={sub.amount} className="font-medium" />
                        <span className="text-xs text-muted-foreground">
                          ×{sub.occurrences} meses
                        </span>
                      </span>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="py-4 text-center text-sm text-muted-foreground">
                  Sin suscripciones detectadas
                </p>
              )
            ) : (
              <Skeleton className="h-20 w-full" />
            )}
          </CardContent>
        </Card>

        <AccountsCard accounts={accounts} />
      </div>
    </div>
  );
}

export default function HomePage() {
  const [kind, setKind] = useState<Me["active_organization_kind"]>(null);

  useEffect(() => {
    api<Me>("/auth/me")
      .then((me) => setKind(me.active_organization_kind ?? "business"))
      .catch(console.error);
  }, []);

  if (!kind) {
    return (
      <div>
        <PageHeader title="Inicio" description="Cargando…" />
        <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-[84px] rounded-xl" />
          ))}
        </div>
      </div>
    );
  }

  return kind === "personal" ? <PersonalDashboard /> : <BusinessDashboard />;
}
