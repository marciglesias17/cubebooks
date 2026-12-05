"use client";

// Employees: list with navigation to the full-page editor and a per-row
// terminate ("dar de baja") action.

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { MoreHorizontal, Plus } from "lucide-react";
import { api, post, ApiError, type Paged } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { DataTable, type Column } from "@/components/app/data-table";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import type { Employee } from "./employee-editor";

function formatPct(value: string | number): string {
  return `${Number(value).toLocaleString("es-AD", { maximumFractionDigits: 2 })} %`;
}

export default function EmployeesPage() {
  const router = useRouter();
  const [employees, setEmployees] = useState<Employee[] | null>(null);

  const refresh = useCallback(() => {
    // include_inactive keeps terminated employees visible ("Baja" badge).
    api<Employee[] | Paged<Employee>>("/payroll/employees?include_inactive=true")
      .then((res) => setEmployees(Array.isArray(res) ? res : res.items))
      .catch(console.error);
  }, []);

  useEffect(refresh, [refresh]);

  function openEdit(employee: Employee) {
    router.push(`/payroll/employees/${employee.id}`);
  }

  async function terminate(employee: Employee) {
    try {
      await post(`/payroll/employees/${employee.id}/deactivate`);
      toast.success("Empleado dado de baja");
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  // Narrow desktops keep name, salary, status and actions; position and the
  // withholding rates move into the name's info tooltip until lg/xl.
  const columns: Column<Employee>[] = [
    {
      key: "name",
      label: "Nombre",
      render: (employee) => (
        <div>
          <div className="font-medium">
            <LongText text={employee.name} className="max-w-40 xl:max-w-64 2xl:max-w-80" />
          </div>
          {employee.tax_id && (
            <div className="text-xs text-muted-foreground">{employee.tax_id}</div>
          )}
        </div>
      ),
    },
    {
      key: "position",
      label: "Puesto",
      showFrom: "lg",
      render: (employee) =>
        employee.position ? (
          <LongText text={employee.position} className="max-w-40 xl:max-w-64 2xl:max-w-80" />
        ) : (
          "—"
        ),
    },
    {
      key: "gross_monthly",
      label: "Bruto mensual",
      className: "text-right",
      render: (employee) => <Money value={employee.gross_monthly} />,
    },
    {
      key: "irpf_pct",
      label: "IRPF %",
      className: "text-right",
      showFrom: "lg",
      render: (employee) => <span className="tabular-nums">{formatPct(employee.irpf_pct)}</span>,
    },
    {
      key: "cass",
      label: "CASS %",
      className: "text-right",
      showFrom: "xl",
      render: (employee) => (
        <span className="tabular-nums">
          {formatPct(employee.cass_employee_pct)}
          <span className="text-muted-foreground"> + {formatPct(employee.cass_employer_pct)}</span>
        </span>
      ),
    },
    {
      key: "active",
      label: "Estado",
      render: (employee) =>
        employee.active ? (
          <Badge variant="outline" className="border-emerald-200 bg-emerald-100 text-emerald-700">
            Activo
          </Badge>
        ) : (
          <Badge variant="outline" className="border-zinc-300 bg-zinc-200 text-zinc-600">
            Baja
          </Badge>
        ),
    },
    {
      key: "actions",
      label: "",
      className: "w-10 text-right",
      render: (employee) => (
        // Stop propagation so the row click (edit) does not fire from the menu.
        <span onClick={(e) => e.stopPropagation()}>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="ghost" size="icon-sm" aria-label="Acciones">
                <MoreHorizontal className="size-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={() => openEdit(employee)}>Editar</DropdownMenuItem>
              {employee.active && (
                <DropdownMenuItem variant="destructive" onSelect={() => terminate(employee)}>
                  Dar de baja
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
        title="Empleados"
        description="Plantilla y condiciones salariales"
        actions={
          <Button asChild>
            <Link href="/payroll/employees/new">
              <Plus className="size-4" />
              Nuevo empleado
            </Link>
          </Button>
        }
      />

      <DataTable
        columns={columns}
        rows={employees ?? []}
        loading={employees === null}
        rowHref={(employee) => `/payroll/employees/${employee.id}`}
        emptyText="Sin empleados"
        footer={
          employees && employees.length > 0 ? (
            <span className="text-muted-foreground">
              {employees.length} empleado{employees.length === 1 ? "" : "s"} ·{" "}
              {employees.filter((e) => e.active).length} activo
              {employees.filter((e) => e.active).length === 1 ? "" : "s"}
            </span>
          ) : undefined
        }
      />
    </div>
  );
}
