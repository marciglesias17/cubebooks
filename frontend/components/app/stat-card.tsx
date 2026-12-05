"use client";

// Compact KPI card; becomes a link when href is provided.
// Grid-friendly: no fixed widths, fills its cell and truncates long text.
// Tighter below md, where the cards sit two per row.

import type { ReactNode } from "react";
import Link from "next/link";
import { Card, CardContent } from "@/components/ui/card";
import { cn } from "@/lib/utils";

type StatCardProps = {
  title: string;
  value: ReactNode;
  hint?: string;
  href?: string;
};

export function StatCard({ title, value, hint, href }: StatCardProps) {
  const card = (
    <Card className={cn("h-full max-md:py-2", href && "transition-colors hover:border-ring/50")}>
      <CardContent className="min-w-0 px-4 py-3 max-md:px-3 max-md:py-1">
        <div className="truncate text-xs font-medium text-muted-foreground">{title}</div>
        <div className="mt-1 truncate text-xl font-bold max-md:text-lg tracking-tight tabular-nums">{value}</div>
        {hint && <div className="mt-0.5 truncate text-xs text-muted-foreground">{hint}</div>}
      </CardContent>
    </Card>
  );
  return href ? (
    <Link href={href} className="block h-full min-w-0">
      {card}
    </Link>
  ) : (
    card
  );
}
