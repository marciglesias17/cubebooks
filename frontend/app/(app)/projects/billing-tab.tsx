"use client";

// Billing tab: what is ready to invoice (approved hours), the fixed-price
// milestones, and the invoices this project has already produced.
//
// Every amount shown here comes from the server preview. The UI never
// recomputes money — doing so would eventually disagree with the invoice editor
// by a cent, and the whole point is that both go through the same pipeline.

import { useCallback, useState } from "react";
import { useRouter } from "next/navigation";
import { FileText, Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { useLoad } from "@/hooks/use-load";
import { api, post, formatMoney, ApiError } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { DataTable, type Column } from "@/components/app/data-table";
import { LongText } from "@/components/app/long-text";
import { StatCard } from "@/components/app/stat-card";
import { InvoiceHoursDialog } from "./invoice-hours-dialog";
import { formatDate, type Milestone, type ProjectTabProps } from "./shared";

type ProjectInvoice = {
  id: string;
  full_number: string | null;
  status: string;
  issue_date: string | null;
  total: string;
  currency: string;
};

export function BillingTab({ project, refresh }: ProjectTabProps) {
  const router = useRouter();
  const [milestones, setMilestones] = useState<Milestone[] | null>(null);
  const [invoices, setInvoices] = useState<ProjectInvoice[]>([]);
  const [pendingHours, setPendingHours] = useState<{ subtotal: string; count: number } | null>(
    null,
  );
  const [hoursDialog, setHoursDialog] = useState(false);
  const [billingMilestones, setBillingMilestones] = useState(false);
  const [name, setName] = useState("");
  const [amount, setAmount] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());

  const fetchData = useCallback(async () => {
    try {
      const [milestoneRows, preview] = await Promise.all([
        api<Milestone[]>(`/projects/${project.id}/milestones`),
        post<{ subtotal: string; entry_count: number }>(
          `/projects/${project.id}/billing/preview`,
          { group_by: "task" },
        ),
      ]);
      setMilestones(milestoneRows);
      setPendingHours({ subtotal: preview.subtotal, count: preview.entry_count });
      setSelected(new Set());
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error cargando la facturación");
    }
    try {
      const list = await api<{ items: ProjectInvoice[] }>(
        `/invoices?project_id=${project.id}&limit=200`,
      );
      setInvoices(list.items);
    } catch {
      setInvoices([]);
    }
  }, [project.id]);
  const { reload: load } = useLoad(fetchData);

  async function addMilestone() {
    if (!name.trim()) {
      toast.error("El hito necesita un nombre");
      return;
    }
    try {
      await post(`/projects/${project.id}/milestones`, {
        name: name.trim(),
        amount: amount || "0",
      });
      setName("");
      setAmount("");
      load();
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error creando el hito");
    }
  }

  async function removeMilestone(milestone: Milestone) {
    try {
      await api(`/projects/${project.id}/milestones/${milestone.id}`, { method: "DELETE" });
      load();
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error eliminando el hito");
    }
  }

  async function invoiceMilestones() {
    if (selected.size === 0) return;
    setBillingMilestones(true);
    try {
      const invoice = await post<{ id: string }>(
        `/projects/${project.id}/billing/milestone-invoice`,
        { milestone_ids: [...selected] },
      );
      toast.success("Borrador de factura creado");
      router.push(`/invoices/${invoice.id}`);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error facturando los hitos");
    } finally {
      setBillingMilestones(false);
    }
  }

  const pendingMilestones = (milestones ?? []).filter((m) => m.status === "pending");
  const pendingAmount = pendingMilestones.reduce((total, m) => total + Number(m.amount), 0);

  const milestoneColumns: Column<Milestone>[] = [
    {
      key: "select",
      label: "",
      className: "w-8",
      render: (milestone) =>
        milestone.status === "pending" ? (
          <input
            type="checkbox"
            aria-label={`Seleccionar ${milestone.name}`}
            checked={selected.has(milestone.id)}
            onChange={() =>
              setSelected((current) => {
                const next = new Set(current);
                if (next.has(milestone.id)) next.delete(milestone.id);
                else next.add(milestone.id);
                return next;
              })
            }
          />
        ) : null,
    },
    {
      key: "name",
      label: "Hito",
      mobile: "title",
      render: (m) => <LongText text={m.name} className="max-w-32 lg:max-w-60 xl:max-w-md" />,
    },
    // Below lg the date moves into the milestone's info tooltip.
    {
      key: "due_date",
      label: "Fecha",
      className: "w-28",
      showFrom: "lg",
      render: (m) => formatDate(m.due_date),
    },
    {
      key: "amount",
      label: "Importe",
      className: "w-32 text-right",
      render: (m) => formatMoney(m.amount, project.currency),
    },
    {
      key: "status",
      label: "Estado",
      className: "w-28",
      render: (m) => (
        <Badge
          variant="outline"
          className={
            m.status === "invoiced"
              ? "border-sky-200 bg-sky-100 text-sky-700"
              : "border-zinc-300 bg-zinc-200 text-zinc-600"
          }
        >
          {m.status === "invoiced" ? "Facturado" : "Pendiente"}
        </Badge>
      ),
    },
    {
      key: "actions",
      label: "",
      className: "w-10 text-right",
      render: (milestone) => (
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Eliminar hito"
          disabled={milestone.status !== "pending"}
          onClick={() => removeMilestone(milestone)}
        >
          <Trash2 className="size-4" />
        </Button>
      ),
    },
  ];

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 max-sm:[&>*:first-child]:col-span-2 sm:grid-cols-3">
        <StatCard
          title="Horas por facturar"
          value={pendingHours ? formatMoney(pendingHours.subtotal, project.currency) : "—"}
          hint={pendingHours ? `${pendingHours.count} imputaciones aprobadas` : undefined}
        />
        <StatCard
          title="Hitos pendientes"
          value={formatMoney(pendingAmount, project.currency)}
          hint={`${pendingMilestones.length} sin facturar`}
        />
        <StatCard title="Facturas emitidas" value={invoices.length} />
      </div>

      {!project.contact_id && (
        <Alert>
          <AlertDescription>
            Este proyecto no tiene cliente. Podrás elegir uno al facturar, o asignarlo en
            Configuración.
          </AlertDescription>
        </Alert>
      )}

      <Card>
        <CardContent className="px-4 py-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold">Horas aprobadas</h2>
              <p className="text-xs text-muted-foreground">
                Solo se factura lo aprobado; los borradores no entran.
              </p>
            </div>
            <Button
              disabled={!pendingHours || pendingHours.count === 0}
              onClick={() => setHoursDialog(true)}
            >
              <FileText className="size-4" />
              Facturar horas
            </Button>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="px-4 py-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold">Hitos</h2>
            <Button
              variant="outline"
              disabled={selected.size === 0 || billingMilestones}
              onClick={invoiceMilestones}
            >
              <FileText className="size-4" />
              Facturar {selected.size > 0 ? `(${selected.size})` : "hitos"}
            </Button>
          </div>

          <div className="mt-3">
            <DataTable
              columns={milestoneColumns}
              rows={milestones ?? []}
              loading={milestones === null}
              emptyText="Sin hitos"
            />
          </div>

          <div className="mt-3 flex flex-wrap items-end gap-2">
            <div className="grid min-w-48 flex-1 gap-2">
              <Label htmlFor="milestone-name">Nuevo hito</Label>
              <Input
                id="milestone-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Fase 1 — diseño"
              />
            </div>
            <div className="grid w-36 gap-2">
              <Label htmlFor="milestone-amount">Importe</Label>
              <Input
                id="milestone-amount"
                type="number"
                min="0"
                step="0.01"
                value={amount}
                onChange={(e) => setAmount(e.target.value)}
              />
            </div>
            <Button variant="outline" onClick={addMilestone}>
              <Plus className="size-4" />
              Añadir
            </Button>
          </div>
        </CardContent>
      </Card>

      {invoices.length > 0 && (
        <Card>
          <CardContent className="px-4 py-4">
            <h2 className="mb-2 text-sm font-semibold">Facturas del proyecto</h2>
            <ul className="space-y-1 text-sm">
              {invoices.map((invoice) => (
                <li key={invoice.id}>
                  <a
                    className="flex items-center justify-between gap-3 rounded-md px-2 py-1.5 hover:bg-muted"
                    href={`/invoices/${invoice.id}`}
                  >
                    <span>{invoice.full_number ?? "Borrador"}</span>
                    <span className="text-muted-foreground">{formatDate(invoice.issue_date)}</span>
                    <span className="tabular-nums">
                      {formatMoney(invoice.total, invoice.currency)}
                    </span>
                  </a>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}

      <InvoiceHoursDialog
        open={hoursDialog}
        onOpenChange={setHoursDialog}
        project={project}
        onInvoiced={load}
      />
    </div>
  );
}
