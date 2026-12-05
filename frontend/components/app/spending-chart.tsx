"use client";

// Spending by category: horizontal bars, one hue for every bar (nominal
// categories are a single series, so no legend and no per-bar colors).
// Top 8 categories, the tail folded into "Otros"; value labeled at each tip.

import {
  Bar,
  BarChart,
  CartesianGrid,
  LabelList,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { formatMoney } from "@/lib/api";

// Single-hue mark validated against the light surface (contrast >= 3:1),
// same blue as the cashflow balance line so the dashboard reads as one system.
const COLOR_BAR = "#2a78d6";
const COLOR_GRID = "#e7e5e4";
const COLOR_TICK = "#78716c";

// Categorical ceiling: past 8 bars the tail folds into "Otros".
const MAX_BARS = 8;
const ROW_HEIGHT = 32; // px per bar band (14px bar + air)
const AXIS_BAND = 36; // room for the x-axis tick row so it never clips

/** One row of the /reports/spending by_category payload. */
export type SpendingCategory = {
  category_id: string | null;
  category_name: string | null;
  total: string; // positive decimal string
};

// Short labels: axis ticks without the currency symbol (recharts wraps a tick
// at the space before "€"), bar tips with it (e.g. "1,2 mil €").
const compact = new Intl.NumberFormat("es-AD", {
  notation: "compact",
  maximumFractionDigits: 1,
});

/** Fold API rows into at most MAX_BARS + "Otros"; null category → "Sin categoría". */
function foldCategories(categories: SpendingCategory[]) {
  const rows = categories.map((c) => ({
    name: c.category_name ?? "Sin categoría",
    total: Math.abs(Number(c.total)),
  }));
  rows.sort((a, b) => b.total - a.total); // API sorts desc already; keep it defensive
  if (rows.length <= MAX_BARS + 1) return rows;
  const tail = rows.slice(MAX_BARS).reduce((sum, row) => sum + row.total, 0);
  return [...rows.slice(0, MAX_BARS), { name: "Otros", total: tail }];
}

export function SpendingChart({ categories }: { categories: SpendingCategory[] }) {
  const data = foldCategories(categories);

  if (data.length === 0) {
    return (
      <p className="py-10 text-center text-sm text-muted-foreground">
        Sin gastos en el periodo
      </p>
    );
  }

  return (
    // Height grows with the row count and includes the axis band, so the card
    // never sprouts an inner scrollbar.
    <div className="w-full" style={{ height: data.length * ROW_HEIGHT + AXIS_BAND }}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart
          data={data}
          layout="vertical"
          // Right margin fits the widest bar-tip label ("123,4 mil €").
          margin={{ top: 4, right: 72, bottom: 0, left: 8 }}
        >
          <CartesianGrid stroke={COLOR_GRID} strokeWidth={1} horizontal={false} />
          <XAxis
            type="number"
            tickLine={false}
            axisLine={{ stroke: COLOR_GRID }}
            tick={{ fill: COLOR_TICK, fontSize: 12 }}
            tickFormatter={(v: number) => compact.format(v)}
          />
          <YAxis
            type="category"
            dataKey="name"
            width={128}
            tickLine={false}
            axisLine={false}
            tick={{ fill: COLOR_TICK, fontSize: 12 }}
            tickFormatter={(name: string) =>
              name.length > 16 ? `${name.slice(0, 15)}…` : name
            }
          />
          <Tooltip
            formatter={(value) => formatMoney(Number(value))}
            cursor={{ fill: "rgba(0, 0, 0, 0.04)" }}
            contentStyle={{ fontSize: 12, borderRadius: 8 }}
          />
          <Bar
            dataKey="total"
            name="Gasto"
            fill={COLOR_BAR}
            barSize={14}
            radius={[0, 4, 4, 0]}
          >
            {/* Value at the bar tip, in muted ink (text never wears the data color) */}
            <LabelList
              dataKey="total"
              position="right"
              formatter={(value: unknown) => `${compact.format(Number(value))} €`}
              style={{ fill: COLOR_TICK, fontSize: 11 }}
            />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
