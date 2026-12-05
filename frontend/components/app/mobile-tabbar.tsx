"use client";

// Mobile bottom tab bar (below md only): quick links to the main sections
// plus a "Más" button that opens the full sidebar sheet. Must be rendered
// inside SidebarProvider — "Más" relies on useSidebar().toggleSidebar(),
// which toggles the mobile Sheet variant of the shadcn Sidebar.

import { useMemo } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Camera,
  FileText,
  Home,
  Landmark,
  Menu,
  PieChart,
  ShoppingCart,
  type LucideIcon,
} from "lucide-react";
import { type OrgKind } from "@/components/app/org-switcher";
import { useSidebar } from "@/components/ui/sidebar";
import { cn } from "@/lib/utils";

// `match` lists the route prefixes that light the tab up when they are not
// under its own href (the tab still links to `href`).
type Tab = { href: string; label: string; icon: LucideIcon; match?: string[] };

// Sections reachable only through the "Más" sheet that belong to a tab.
const SALES_MATCH = ["/invoices", "/quotes", "/contracts", "/services"];
const BANK_MATCH = ["/banking", "/treasury", "/recon"];

// Tabs follow the active organization kind, the same way navFor() does in
// components/app/sidebar.tsx. Personal orgs need their own set: the business
// tabbar links to /invoices, which the backend rejects with 403 on personal
// orgs (require_business_org), and to /purchases, which is nearly always empty
// there because personal spending lives on the bank transaction itself, not on
// Expense rows. /purchases stays reachable from the "Más" sheet.
const BUSINESS_TABS: Tab[] = [
  { href: "/", label: "Inicio", icon: Home },
  { href: "/invoices", label: "Ventas", icon: FileText, match: SALES_MATCH },
  { href: "/purchases", label: "Gastos", icon: ShoppingCart },
  { href: "/banking", label: "Bancos", icon: Landmark, match: BANK_MATCH },
];

const PERSONAL_TABS: Tab[] = [
  { href: "/", label: "Inicio", icon: Home },
  { href: "/banking", label: "Movimientos", icon: Landmark, match: BANK_MATCH },
  { href: "/reports/spending", label: "Informe", icon: PieChart },
  { href: "/purchases/scanner", label: "Escáner", icon: Camera },
];

/** Tabs for the active organization kind. Anything other than "personal"
 *  (including null, i.e. a user without memberships) falls back to the
 *  business tabs, mirroring navFor() in components/app/sidebar.tsx. */
function tabsFor(kind: OrgKind | null): Tab[] {
  return kind === "personal" ? PERSONAL_TABS : BUSINESS_TABS;
}

function matchesPrefix(pathname: string, href: string) {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}

/** The active tab owns the longest prefix (its href or one of its `match`
 *  entries) of the current pathname, mirroring components/app/sidebar.tsx:
 *  /purchases/scanner lights "Escáner", not a tab that only owns /purchases. */
function activeHref(pathname: string, tabs: Tab[]): string | null {
  let best: string | null = null;
  let bestLength = -1;
  for (const { href, match } of tabs) {
    for (const prefix of [href, ...(match ?? [])]) {
      if (matchesPrefix(pathname, prefix) && prefix.length > bestLength) {
        best = href;
        bestLength = prefix.length;
      }
    }
  }
  return best;
}

export function MobileTabbar({ kind }: { kind: OrgKind | null }) {
  const pathname = usePathname();
  const { toggleSidebar, openMobile } = useSidebar();
  const tabs = useMemo(() => tabsFor(kind), [kind]);
  const active = useMemo(() => activeHref(pathname, tabs), [pathname, tabs]);

  return (
    <nav
      aria-label="Navegación principal"
      className="fixed inset-x-0 bottom-0 z-40 border-t bg-background/95 pb-[env(safe-area-inset-bottom)] backdrop-blur supports-[backdrop-filter]:bg-background/80 md:hidden"
    >
      {/* auto-cols-fr keeps the cells even for any tab count, so adding or
          removing a tab in one mode never unbalances the other. */}
      <div className="grid h-14 grid-flow-col auto-cols-fr">
        {tabs.map((tab) => {
          const isActive = active === tab.href;
          return (
            <Link
              key={tab.href}
              href={tab.href}
              aria-current={isActive ? "page" : undefined}
              className={cn(
                "flex min-w-0 flex-col items-center justify-center gap-0.5 px-0.5 text-[11px] font-medium transition-colors",
                isActive ? "text-foreground" : "text-muted-foreground",
              )}
            >
              <tab.icon className="size-5" aria-hidden="true" />
              {/* Single-word labels ("Movimientos") cannot wrap and nearly fill
                  a 64px cell at 320px; clamp instead of letting them collide. */}
              <span className="max-w-full truncate">{tab.label}</span>
            </Link>
          );
        })}
        <button
          type="button"
          onClick={toggleSidebar}
          aria-haspopup="dialog"
          aria-expanded={openMobile}
          className="flex min-w-0 flex-col items-center justify-center gap-0.5 px-0.5 text-[11px] font-medium text-muted-foreground transition-colors"
        >
          <Menu className="size-5" aria-hidden="true" />
          <span className="max-w-full truncate">Más</span>
        </button>
      </div>
    </nav>
  );
}
