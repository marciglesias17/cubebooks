"use client";

// Services catalog: reusable products/services for invoice lines. Searchable
// list with state tabs; create/edit live on /services/new and /services/[id],
// with archive/reactivate available from the row menu.

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { MoreHorizontal, Plus } from "lucide-react";
import { toast } from "sonner";
import { api, post, put, qs, ApiError } from "@/lib/api";
import { useUrlFilters } from "@/lib/use-url-filters";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { DataTable, type Column } from "@/components/app/data-table";
import { FilterBar, SearchInput } from "@/components/app/filter-bar";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import type { Service } from "@/components/app/service-picker";

// --- Types -------------------------------------------------------------------

type Tax = { id: string; name: string; rate: string; is_default: boolean };

const ACTIVE_BADGE = "border-emerald-200 bg-emerald-100 text-emerald-700";
const ARCHIVED_BADGE = "border-zinc-300 bg-zinc-200 text-zinc-600";

// The state tabs are a filter of the list. The URL carries the backend's
// `active` flag (`?active=true|false`); no parameter means "Todos".
const STATE_TO_ACTIVE: Record<string, string> = { all: "", active: "true", archived: "false" };
const ACTIVE_TO_STATE: Record<string, string> = { "": "all", true: "active", false: "archived" };

// What the URL may carry for each filter; anything else falls back to the default.
const FILTER_RULES = { active: ["true", "false"] };

// --- Page ----------------------------------------------------------------------

export default function ServicesPage() {
  const router = useRouter();
  const [services, setServices] = useState<Service[] | null>(null);
  const [taxes, setTaxes] = useState<Tax[]>([]);
  // Filters live in the URL so a reload or a shared link restores the view.
  const [filters, setFilters] = useUrlFilters(
    { q: "", active: "" },
    { allowed: FILTER_RULES },
  );

  const refresh = useCallback(() => {
    api<Service[]>(`/services${qs({ q: filters.q, active: filters.active })}`)
      .then(setServices)
      .catch(console.error);
  }, [filters]);

  useEffect(refresh, [refresh]);

  useEffect(() => {
    api<Tax[]>("/catalog/taxes").then(setTaxes).catch(console.error);
  }, []);

  async function archive(service: Service) {
    try {
      await post(`/services/${service.id}/archive`);
      toast.success("Servicio archivado");
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  async function reactivate(service: Service) {
    // PUT replaces the whole service: resend every field with active back on.
    try {
      await put(`/services/${service.id}`, {
        code: service.code,
        name: service.name,
        description: service.description,
        unit_price: service.unit_price,
        tax_id: service.tax_id,
        category_id: service.category_id,
        active: true,
      });
      toast.success("Servicio reactivado");
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  // Narrow desktops move code and description into the name's info tooltip
  // below lg, and the tax below xl; long names and descriptions are clipped to
  // one line.
  const columns: Column<Service>[] = [
    {
      key: "code",
      label: "Código",
      className: "w-28",
      showFrom: "lg",
      render: (service) =>
        service.code ? <span className="font-mono text-xs">{service.code}</span> : "—",
    },
    {
      key: "name",
      label: "Nombre",
      mobile: "title",
      render: (service) => (
        <span className="font-medium">
          <LongText
            text={service.name}
            className="max-w-48 lg:max-w-40 xl:max-w-56 2xl:max-w-72"
          />
        </span>
      ),
    },
    {
      key: "description",
      label: "Descripción",
      showFrom: "lg",
      render: (service) =>
        service.description ? (
          <span className="text-muted-foreground">
            <LongText text={service.description} className="max-w-36 xl:max-w-60 2xl:max-w-80" />
          </span>
        ) : (
          "—"
        ),
    },
    {
      key: "unit_price",
      label: "Precio",
      className: "w-28 text-right",
      render: (service) => <Money value={service.unit_price} />,
    },
    {
      key: "tax",
      label: "Impuesto",
      className: "w-32",
      showFrom: "xl",
      render: (service) => taxes.find((tax) => tax.id === service.tax_id)?.name ?? "—",
    },
    {
      key: "active",
      label: "Estado",
      className: "w-28",
      render: (service) => (
        <Badge variant="outline" className={service.active ? ACTIVE_BADGE : ARCHIVED_BADGE}>
          {service.active ? "Activo" : "Archivado"}
        </Badge>
      ),
    },
    {
      key: "actions",
      label: "",
      className: "w-10 text-right",
      render: (service) => (
        // Stop propagation so the row click (edit) does not fire from the menu.
        <span onClick={(e) => e.stopPropagation()}>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="ghost" size="icon-sm" aria-label="Acciones">
                <MoreHorizontal className="size-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={() => router.push(`/services/${service.id}`)}>
                Editar
              </DropdownMenuItem>
              {service.active ? (
                <DropdownMenuItem variant="destructive" onSelect={() => archive(service)}>
                  Archivar
                </DropdownMenuItem>
              ) : (
                <DropdownMenuItem onSelect={() => reactivate(service)}>
                  Reactivar
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </span>
      ),
    },
  ];

  return (
    <div>
      <PageHeader
        title="Servicios"
        description="Catálogo de productos y servicios para tus facturas"
        actions={
          <Button asChild>
            <Link href="/services/new">
              <Plus className="size-4" />
              Nuevo servicio
            </Link>
          </Button>
        }
      />

      <FilterBar>
        <Tabs
          value={ACTIVE_TO_STATE[filters.active]}
          onValueChange={(state) => setFilters({ active: STATE_TO_ACTIVE[state] ?? "" })}
        >
          <TabsList>
            <TabsTrigger value="all">Todos</TabsTrigger>
            <TabsTrigger value="active">Activos</TabsTrigger>
            <TabsTrigger value="archived">Archivados</TabsTrigger>
          </TabsList>
        </Tabs>
        <SearchInput
          value={filters.q}
          onChange={(q) => setFilters({ q })}
          placeholder="Buscar por nombre o código…"
          className="ml-auto"
        />
      </FilterBar>

      <DataTable
        columns={columns}
        rows={services ?? []}
        loading={services === null}
        rowHref={(service) => `/services/${service.id}`}
        emptyText="Sin servicios"
        footer={
          services && services.length > 0 ? (
            <span className="text-muted-foreground">
              {services.length} servicio{services.length === 1 ? "" : "s"}
            </span>
          ) : undefined
        }
      />
    </div>
  );
}
