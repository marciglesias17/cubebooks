"use client";

// Application sidebar built on the official shadcn/ui Sidebar primitives:
// grouped collapsible nav, active-route highlighting, user block + logout.
// Dark "Holded-like" palette comes from the --sidebar tokens in globals.css.

import { useEffect, useMemo, useState } from "react";
import Image from "next/image";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  BadgeEuro,
  BarChart3,
  BookOpen,
  ChevronRight,
  FileText,
  FolderKanban,
  Home,
  Landmark,
  LogOut,
  Percent,
  Plug,
  ScrollText,
  Search,
  Send,
  Settings,
  Shield,
  ShoppingCart,
  Users,
  X,
  type LucideIcon,
} from "lucide-react";
import { post } from "@/lib/api";
import { fullNavigate } from "@/lib/navigate";
import { forgetDrafts } from "@/hooks/use-form-draft";
import { openCommandPalette } from "@/components/app/command-palette";
import { OrgSwitcher, type OrgKind, type OrgSummary } from "@/components/app/org-switcher";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarMenuSub,
  SidebarMenuSubButton,
  SidebarMenuSubItem,
  useSidebar,
} from "@/components/ui/sidebar";

type NavLeaf = { href: string; label: string };
type NavItem =
  | { kind: "link"; href: string; label: string; icon: LucideIcon }
  | { kind: "group"; label: string; icon: LucideIcon; children: NavLeaf[] };

const NAV: NavItem[] = [
  { kind: "link", href: "/", label: "Inicio", icon: Home },
  {
    kind: "group",
    label: "Ventas",
    icon: FileText,
    children: [
      { href: "/invoices", label: "Facturas" },
      { href: "/invoices/recurring", label: "Recurrentes" },
      { href: "/quotes", label: "Presupuestos" },
      { href: "/contracts", label: "Contratos" },
      { href: "/services", label: "Servicios" },
    ],
  },
  {
    kind: "group",
    label: "Compras",
    icon: ShoppingCart,
    children: [
      { href: "/purchases", label: "Facturas" },
      { href: "/purchases/scanner", label: "Escáner" },
    ],
  },
  {
    kind: "group",
    label: "Proyectos",
    icon: FolderKanban,
    children: [
      { href: "/projects", label: "Proyectos" },
      { href: "/projects/timesheet", label: "Parte de horas" },
    ],
  },
  { kind: "link", href: "/contacts", label: "Contactos", icon: Users },
  { kind: "link", href: "/communications", label: "Comunicaciones", icon: Send },
  {
    kind: "group",
    label: "Tesorería",
    icon: Landmark,
    children: [
      { href: "/treasury", label: "Cuentas" },
      { href: "/banking", label: "Movimientos" },
      { href: "/treasury/cashflow", label: "Cashflow" },
      { href: "/treasury/payments", label: "Pagos y cobros" },
      { href: "/recon", label: "Conciliación" },
    ],
  },
  {
    kind: "group",
    label: "Contabilidad",
    icon: BookOpen,
    children: [
      { href: "/accounting/journal", label: "Libro diario" },
      { href: "/accounting/ledger", label: "Libro mayor" },
      { href: "/accounting/chart", label: "Plan de cuentas" },
    ],
  },
  {
    kind: "group",
    label: "RRHH",
    icon: BadgeEuro,
    children: [
      { href: "/payroll", label: "Nóminas" },
      { href: "/payroll/employees", label: "Empleados" },
    ],
  },
  {
    kind: "group",
    label: "Analítica",
    icon: BarChart3,
    children: [
      { href: "/analytics", label: "Informes" },
      { href: "/analytics/pnl", label: "Pérdidas y ganancias" },
      { href: "/analytics/balance", label: "Balance" },
      { href: "/analytics/trial-balance", label: "Sumas y saldos" },
      { href: "/analytics/sales", label: "Ventas" },
      { href: "/analytics/purchases", label: "Compras" },
      { href: "/analytics/bank-flows", label: "Banco" },
      { href: "/analytics/projects", label: "Proyectos" },
      { href: "/reports/spending", label: "Gastos por categoría" },
    ],
  },
  { kind: "link", href: "/taxes", label: "Impuestos", icon: Percent },
  // Its own entry rather than only a Settings tab: the half that matters is
  // "which assistants can reach my books, and how do I cut one off" — that is
  // security, and you look for it in a hurry.
  { kind: "link", href: "/settings/asistentes", label: "Asistentes IA", icon: Plug },
  { kind: "link", href: "/settings", label: "Configuración", icon: Settings },
];

// Groups/links hidden when the active organization is a personal one: the
// backend rejects business-only modules with 403 on personal orgs.
const PERSONAL_HIDDEN = new Set([
  "Ventas", "Contabilidad", "RRHH", "Impuestos", "Comunicaciones", "Proyectos",
]);

// Analytics reports that make sense without invoicing/accounting; the rest of
// the "Analítica" children are business-only and hidden on personal orgs.
const PERSONAL_ANALYTICS = new Set(["/analytics", "/analytics/bank-flows", "/reports/spending"]);

/** Nav items for the active organization kind. Personal orgs hide the
 *  business-only sections, reframe "Compras" as "Gastos" and keep only the
 *  personal-friendly analytics reports. */
function navFor(kind: OrgKind | null | undefined): NavItem[] {
  if (kind !== "personal") return NAV;
  return NAV.filter((item) => !PERSONAL_HIDDEN.has(item.label)).map((item) => {
    if (item.kind !== "group") return item;
    if (item.label === "Compras") {
      return {
        ...item,
        label: "Gastos",
        children: [
          { href: "/purchases", label: "Gastos" },
          { href: "/purchases/scanner", label: "Escáner" },
        ],
      };
    }
    if (item.label === "Analítica") {
      return {
        ...item,
        children: item.children.filter((child) => PERSONAL_ANALYTICS.has(child.href)),
      };
    }
    return item;
  });
}

function matchesPrefix(pathname: string, href: string) {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}

/** The active href is the longest nav prefix of the current pathname, so
 *  /treasury/cashflow highlights Cashflow instead of Cuentas. */
function activeHref(pathname: string, items: NavItem[]): string | null {
  const hrefs = items.flatMap((item) =>
    item.kind === "link" ? [item.href] : item.children.map((c) => c.href),
  );
  let best: string | null = null;
  for (const href of hrefs) {
    if (matchesPrefix(pathname, href) && (best === null || href.length > best.length)) {
      best = href;
    }
  }
  return best;
}

export type SidebarUser = {
  id: string;
  name: string;
  email: string;
  role: string;
  is_superadmin: boolean;
  organizations: OrgSummary[];
  active_organization_id: string | null;
  active_organization_kind: OrgKind | null;
};

/** Company logo uploaded in Settings → Facturas; falls back to the CubeBooks
 *  brand logo (white variant for the dark sidebar). Both render on a
 *  transparent background — upload a light logo so it reads on the dark rail. */
function CompanyLogo() {
  const [missing, setMissing] = useState(false);
  if (missing) {
    // self-start + object-contain stop the flex-col header from stretching
    // the logo to full width (which distorted its aspect ratio).
    return (
      <Image
        src="/cubebooks-logo-white.png?v=3"
        alt="CubeBooks"
        width={1338}
        height={480}
        // Served as-is: the file is tiny and versioned with ?v=, which the
        // optimizer would reject without an images.localPatterns entry.
        unoptimized
        className="h-14 w-auto max-w-[220px] self-start object-contain"
      />
    );
  }
  return (
    // The logo is a user-uploaded blob served by the API with an unknown size
    // and format, so next/image's optimizer does not apply.
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src="/api/settings/company/logo"
      alt="Logo"
      className="max-h-10 w-fit max-w-[190px] self-start object-contain"
      onError={() => setMissing(true)}
    />
  );
}

export function AppSidebar({ user }: { user: SidebarUser }) {
  const pathname = usePathname();
  const items = useMemo(
    () => navFor(user.active_organization_kind),
    [user.active_organization_kind],
  );
  const active = useMemo(() => activeHref(pathname, items), [pathname, items]);
  const { isMobile, setOpenMobile } = useSidebar();

  // The mobile sheet ("Más") closes on any route change. Taps on links are
  // already handled inside the Sidebar primitive; this covers router.push()
  // (search results, redirects) and the browser back gesture.
  useEffect(() => {
    setOpenMobile(false);
  }, [pathname, setOpenMobile]);

  return (
    <Sidebar collapsible="offcanvas">
      <SidebarHeader className="px-4 py-3 max-md:pt-[calc(0.75rem_+_env(safe-area-inset-top))]">
        {isMobile ? (
          // The sheet has no close affordance of its own (the primitive hides
          // the default one), so give touch users a 44px target.
          <div className="flex items-start justify-between gap-2">
            <CompanyLogo />
            <button
              type="button"
              aria-label="Cerrar menú"
              onClick={() => setOpenMobile(false)}
              className="-mt-1.5 -mr-2.5 flex size-11 shrink-0 items-center justify-center rounded-md text-sidebar-foreground/70 transition-colors active:bg-sidebar-accent active:text-sidebar-accent-foreground"
            >
              <X className="size-5" />
            </button>
          </div>
        ) : (
          <CompanyLogo />
        )}
        <OrgSwitcher
          organizations={user.organizations}
          activeOrganizationId={user.active_organization_id}
        />
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton
              onClick={() => {
                // Close the sheet first, otherwise the palette opens on top
                // of it and the sheet is still there after picking a result.
                setOpenMobile(false);
                openCommandPalette();
              }}
              className="text-sidebar-foreground/70"
            >
              <Search />
              <span className="flex-1 text-left">Buscar…</span>
              <kbd className="pointer-events-none inline-flex h-5 max-md:hidden items-center gap-0.5 rounded border border-sidebar-border bg-sidebar-accent/40 px-1.5 font-mono text-[10px] font-medium text-sidebar-foreground/60">
                ⌘K
              </kbd>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>

      <SidebarContent>
        <SidebarMenu className="px-2">
          {items.map((item) => {
            if (item.kind === "link") {
              return (
                <SidebarMenuItem key={item.href}>
                  <SidebarMenuButton asChild isActive={active === item.href}>
                    <Link href={item.href}>
                      <item.icon />
                      <span>{item.label}</span>
                    </Link>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              );
            }
            const hasActiveChild = item.children.some((c) => c.href === active);
            return (
              <Collapsible
                key={item.label}
                asChild
                defaultOpen={hasActiveChild}
                className="group/collapsible"
              >
                <SidebarMenuItem>
                  <CollapsibleTrigger asChild>
                    <SidebarMenuButton>
                      <item.icon />
                      <span className="text-[11px] font-semibold tracking-wider uppercase">
                        {item.label}
                      </span>
                      <ChevronRight className="ml-auto transition-transform duration-200 group-data-[state=open]/collapsible:rotate-90" />
                    </SidebarMenuButton>
                  </CollapsibleTrigger>
                  <CollapsibleContent>
                    <SidebarMenuSub>
                      {item.children.map((child) => (
                        <SidebarMenuSubItem key={child.href}>
                          <SidebarMenuSubButton asChild isActive={active === child.href}>
                            <Link href={child.href}>
                              <span>{child.label}</span>
                            </Link>
                          </SidebarMenuSubButton>
                        </SidebarMenuSubItem>
                      ))}
                    </SidebarMenuSub>
                  </CollapsibleContent>
                </SidebarMenuItem>
              </Collapsible>
            );
          })}

          {/* Audit trail: organization admins (and superadmins) only. */}
          {(user.role === "admin" || user.is_superadmin) && (
            <SidebarMenuItem>
              <SidebarMenuButton asChild isActive={matchesPrefix(pathname, "/audit")}>
                <Link href="/audit">
                  <ScrollText />
                  <span>Auditoría</span>
                </Link>
              </SidebarMenuButton>
            </SidebarMenuItem>
          )}

          {/* Platform administration: superadmin-only, so it lives outside
              the static NAV const and renders after "Configuración". */}
          {user.is_superadmin && (
            <SidebarMenuItem>
              <SidebarMenuButton asChild isActive={matchesPrefix(pathname, "/admin")}>
                <Link href="/admin">
                  <Shield />
                  <span>Administración</span>
                </Link>
              </SidebarMenuButton>
            </SidebarMenuItem>
          )}
        </SidebarMenu>
      </SidebarContent>

      {/* Below md the footer sits on the home-indicator strip: pad it with the
          safe-area inset and make "Cerrar sesión" a full-width 44px row. */}
      <SidebarFooter className="border-t border-sidebar-border px-4 py-3 text-xs max-md:pb-[calc(0.75rem_+_env(safe-area-inset-bottom))]">
        <Link
          href="/settings/mi-cuenta"
          className="block rounded-sm outline-hidden transition-colors hover:text-sidebar-accent-foreground focus-visible:ring-2 focus-visible:ring-sidebar-ring max-md:flex max-md:min-h-11 max-md:flex-col max-md:justify-center"
        >
          <div className="truncate font-medium">{user.name}</div>
          <div className="truncate text-sidebar-foreground/60">{user.email}</div>
        </Link>
        <button
          type="button"
          className="mt-1 inline-flex items-center gap-1.5 text-sidebar-foreground/70 transition-colors hover:text-sidebar-foreground max-md:mt-0 max-md:flex max-md:min-h-11 max-md:w-full max-md:gap-2 max-md:text-sm"
          onClick={async () => {
            await post("/auth/logout");
            // An explicit logout leaves nothing of this user behind: the
            // unsaved drafts go, and a full navigation drops whatever the
            // page still holds in memory before the next person logs in.
            forgetDrafts();
            fullNavigate("/login");
          }}
        >
          <LogOut className="size-3.5 max-md:size-4" />
          Cerrar sesión
        </button>
      </SidebarFooter>
    </Sidebar>
  );
}
