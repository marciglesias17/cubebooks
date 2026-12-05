"use client";

// Taxes: quarterly IGI (charged vs borne) summary cards plus the annual
// P&L (income, expenses by category, result) for the selected year.

import { useEffect, useState } from "react";
import { useUrlFilters } from "@/lib/use-url-filters";
import { api, formatMoney } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";

type TaxSummary = {
  period: { from: string; to: string };
  tax_charged: string;
  tax_borne: string;
  net: string;
};

type Pnl = {
  year: number;
  income: string;
  expenses_by_category: { category: string; total: string }[];
  total_expenses: string;
  result: string;
};

const QUARTER_LABELS = ["1er trimestre", "2º trimestre", "3er trimestre", "4º trimestre"];
const QUARTER_MONTHS = ["ene – mar", "abr – jun", "jul – sep", "oct – dic"];

function QuarterCard({ quarter, data }: { quarter: number; data: TaxSummary | null }) {
  const net = data ? Number(data.net) : 0;
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm font-semibold">{QUARTER_LABELS[quarter - 1]}</CardTitle>
        <p className="text-xs text-muted-foreground">{QUARTER_MONTHS[quarter - 1]}</p>
      </CardHeader>
      <CardContent>
        {data ? (
          <div className="space-y-1.5 text-sm">
            <div className="flex items-center justify-between">
              <span className="text-muted-foreground">IGI repercutido</span>
              <span className="font-medium tabular-nums">{formatMoney(data.tax_charged)}</span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-muted-foreground">IGI soportado</span>
              <span className="font-medium tabular-nums">{formatMoney(data.tax_borne)}</span>
            </div>
            <Separator className="my-2" />
            <div className="flex items-center justify-between font-semibold">
              <span>Neto</span>
              <span
                className={
                  net > 0
                    ? "text-red-600 tabular-nums"
                    : net < 0
                      ? "text-emerald-600 tabular-nums"
                      : "tabular-nums"
                }
              >
                {formatMoney(data.net)}
              </span>
            </div>
            <p className="text-xs text-muted-foreground">
              {net > 0 ? "A ingresar" : net < 0 ? "A tu favor" : "Sin saldo"}
            </p>
          </div>
        ) : (
          <Skeleton className="h-24 w-full" />
        )}
      </CardContent>
    </Card>
  );
}

// Years offered by the selector: the current one and the five before.
function selectableYears(): number[] {
  const current = new Date().getFullYear();
  return Array.from({ length: 6 }, (_, i) => current - i);
}

// What the URL may carry as year; anything else falls back to the current one.
const FILTER_RULES = {
  year: (value: string) => selectableYears().map(String).includes(value),
};

export default function TaxesPage() {
  const years = selectableYears();

  // The year lives in the URL (?year=2025); the current year is left out.
  const [filters, setFilters] = useUrlFilters(
    { year: String(years[0]) },
    { allowed: FILTER_RULES },
  );
  // An explicit empty ?year= has no meaning here: treat it as the current year.
  const year = Number(filters.year) || years[0];
  // Fetched data is keyed by year so switching years shows skeletons without
  // resetting state synchronously inside the effect.
  const [quarterData, setQuarterData] = useState<{ year: number; data: TaxSummary[] } | null>(null);
  const [pnlData, setPnlData] = useState<Pnl | null>(null);

  useEffect(() => {
    let cancelled = false;
    Promise.all(
      [1, 2, 3, 4].map((q) => api<TaxSummary>(`/reports/tax-summary?year=${year}&quarter=${q}`)),
    )
      .then((data) => {
        if (!cancelled) setQuarterData({ year, data });
      })
      .catch(console.error);
    api<Pnl>(`/reports/pnl?year=${year}`)
      .then((res) => {
        if (!cancelled) setPnlData(res);
      })
      .catch(console.error);
    return () => {
      cancelled = true;
    };
  }, [year]);

  const quarters = quarterData?.year === year ? quarterData.data : null;
  const pnl = pnlData?.year === year ? pnlData : null;
  const result = pnl ? Number(pnl.result) : 0;

  return (
    <div>
      <PageHeader
        title="Impuestos"
        description="Resumen de IGI por trimestre y resultado anual"
        actions={
          <Select value={String(year)} onValueChange={(v) => setFilters({ year: v })}>
            <SelectTrigger className="h-9 w-28 bg-card">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {years.map((y) => (
                <SelectItem key={y} value={String(y)}>
                  {y}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        }
      />

      {/* Quarterly IGI cards */}
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {[1, 2, 3, 4].map((q) => (
          <QuarterCard key={q} quarter={q} data={quarters ? quarters[q - 1] : null} />
        ))}
      </div>

      {/* Annual P&L */}
      <Card className="mt-4">
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-semibold">Cuenta de resultados {year}</CardTitle>
        </CardHeader>
        <CardContent>
          {pnl ? (
            <div className="space-y-4">
              <div className="flex items-center justify-between text-sm">
                <span className="font-medium">Ingresos</span>
                <Money value={pnl.income} className="font-semibold text-emerald-700" />
              </div>

              <div>
                <div className="mb-2 text-xs font-medium tracking-wider text-muted-foreground uppercase">
                  Gastos por categoría
                </div>
                <div className="overflow-hidden rounded-lg border">
                  <Table className="text-sm">
                    <TableHeader>
                      <TableRow className="bg-muted/50 hover:bg-muted/50">
                        <TableHead className="h-9 text-xs font-medium text-muted-foreground">
                          Categoría
                        </TableHead>
                        <TableHead className="h-9 text-right text-xs font-medium text-muted-foreground">
                          Total
                        </TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {pnl.expenses_by_category.map((row) => (
                        <TableRow key={row.category}>
                          <TableCell className="py-2">
                            {/* Category names run up to 100 characters. */}
                            <LongText
                              text={row.category}
                              className="max-w-64 lg:max-w-lg xl:max-w-2xl"
                            />
                          </TableCell>
                          <TableCell className="py-2 text-right tabular-nums">
                            {formatMoney(row.total)}
                          </TableCell>
                        </TableRow>
                      ))}
                      {pnl.expenses_by_category.length === 0 && (
                        <TableRow>
                          <TableCell
                            colSpan={2}
                            className="h-16 text-center text-muted-foreground"
                          >
                            Sin gastos este año
                          </TableCell>
                        </TableRow>
                      )}
                    </TableBody>
                  </Table>
                  <div className="flex items-center justify-between border-t bg-muted/50 px-3 py-2 text-sm font-medium">
                    <span>Total gastos</span>
                    <span className="tabular-nums">{formatMoney(pnl.total_expenses)}</span>
                  </div>
                </div>
              </div>

              <Separator />
              <div className="flex items-center justify-between text-base font-bold">
                <span>Resultado</span>
                <span
                  className={result >= 0 ? "text-emerald-700 tabular-nums" : "text-red-600 tabular-nums"}
                >
                  {formatMoney(pnl.result)}
                </span>
              </div>
            </div>
          ) : (
            <Skeleton className="h-48 w-full" />
          )}
        </CardContent>
      </Card>
    </div>
  );
}
