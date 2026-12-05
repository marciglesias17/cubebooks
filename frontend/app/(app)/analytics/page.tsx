// Analytics landing ("Informes"): a card per available report, Holded-style.
// Static grid of links, so this stays a server component.

import Link from "next/link";
import {
  Landmark,
  ListOrdered,
  PieChart,
  Receipt,
  Scale,
  ShoppingCart,
  TrendingUp,
  type LucideIcon,
} from "lucide-react";
import { Card, CardContent } from "@/components/ui/card";
import { PageHeader } from "@/components/app/page-header";

type Report = {
  href: string;
  title: string;
  description: string;
  icon: LucideIcon;
};

const REPORTS: Report[] = [
  {
    href: "/analytics/pnl",
    title: "Pérdidas y ganancias",
    description: "Ingresos, gastos y resultado del periodo",
    icon: TrendingUp,
  },
  {
    href: "/analytics/balance",
    title: "Balance",
    description: "Activo, pasivo y patrimonio neto a una fecha",
    icon: Scale,
  },
  {
    href: "/analytics/trial-balance",
    title: "Sumas y saldos",
    description: "Balance de comprobación por cuenta contable",
    icon: ListOrdered,
  },
  {
    href: "/analytics/sales",
    title: "Ventas",
    description: "Facturación por cliente y evolución mensual",
    icon: Receipt,
  },
  {
    href: "/analytics/purchases",
    title: "Compras",
    description: "Gasto por proveedor, categoría y mes",
    icon: ShoppingCart,
  },
  {
    href: "/analytics/bank-flows",
    title: "Banco",
    description: "Entradas y salidas mensuales por cuenta bancaria",
    icon: Landmark,
  },
  {
    href: "/reports/spending",
    title: "Gastos por categoría",
    description: "Distribución del gasto y evolución de movimientos",
    icon: PieChart,
  },
];

export default function AnalyticsIndexPage() {
  return (
    <div>
      <PageHeader
        title="Informes"
        description="Analítica del negocio: resultados, ventas, compras y tesorería"
      />

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {REPORTS.map((report) => (
          <Link key={report.href} href={report.href}>
            <Card className="h-full transition-colors hover:border-ring/50">
              <CardContent className="flex items-start gap-3 px-4 py-4">
                <div className="rounded-md bg-muted p-2 text-muted-foreground">
                  <report.icon className="size-5" />
                </div>
                <div>
                  <div className="text-sm font-semibold">{report.title}</div>
                  <p className="mt-0.5 text-xs text-muted-foreground">{report.description}</p>
                </div>
              </CardContent>
            </Card>
          </Link>
        ))}
      </div>
    </div>
  );
}
