"use client";

// Monthly cashflow: inflow/outflow bars + end-of-month balance line.
// Single EUR axis; palette validated for CVD separation and surface contrast.

import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { formatMoney } from "@/lib/api";

// Validated trio (light surface): green inflow, red outflow, blue balance.
const COLOR_INFLOW = "#0ca30c";
const COLOR_OUTFLOW = "#d03b3b";
const COLOR_BALANCE = "#2a78d6";
const COLOR_GRID = "#e7e5e4";
const COLOR_TICK = "#78716c";

export type CashflowMonth = {
  month: string;
  inflow: string;
  outflow: string;
  net: string;
  balance_end: string;
};

// Short axis labels (e.g. "1,2 mil"), without the currency symbol: recharts
// wraps a tick at the space before "€" on narrow screens. The tooltip keeps it.
const compact = new Intl.NumberFormat("es-AD", {
  notation: "compact",
  maximumFractionDigits: 1,
});

export function CashflowChart({ months }: { months: CashflowMonth[] }) {
  const data = months.map((m) => ({
    month: m.month,
    Entradas: Number(m.inflow),
    Salidas: Number(m.outflow),
    Saldo: Number(m.balance_end),
  }));

  return (
    <div className="h-72 w-full">
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={data} barGap={2} margin={{ top: 16, right: 8, bottom: 0, left: 8 }}>
          <CartesianGrid stroke={COLOR_GRID} strokeWidth={1} vertical={false} />
          <XAxis
            dataKey="month"
            tickLine={false}
            axisLine={{ stroke: COLOR_GRID }}
            tick={{ fill: COLOR_TICK, fontSize: 12 }}
          />
          <YAxis
            tickLine={false}
            axisLine={false}
            width={56}
            tick={{ fill: COLOR_TICK, fontSize: 12 }}
            tickFormatter={(v: number) => compact.format(v)}
          />
          <Tooltip
            formatter={(value) => formatMoney(Number(value))}
            cursor={{ fill: "rgba(0, 0, 0, 0.04)" }}
            contentStyle={{ fontSize: 12, borderRadius: 8 }}
          />
          <Legend wrapperStyle={{ fontSize: 12 }} iconSize={10} />
          <Bar dataKey="Entradas" fill={COLOR_INFLOW} barSize={14} radius={[4, 4, 0, 0]} />
          <Bar dataKey="Salidas" fill={COLOR_OUTFLOW} barSize={14} radius={[4, 4, 0, 0]} />
          <Line
            type="monotone"
            dataKey="Saldo"
            stroke={COLOR_BALANCE}
            strokeWidth={2}
            dot={false}
            activeDot={{ r: 4 }}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}
