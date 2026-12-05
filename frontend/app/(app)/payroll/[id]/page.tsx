"use client";

// Payroll run detail: per-state actions (confirm / unconfirm / mark paid),
// payslip table with PDF management and, while draft, inline editing of
// each payslip's amounts with a live net preview.

import { use, useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api, post, put, ApiError, formatMoney } from "@/lib/api";
import { filenameFromDisposition } from "@/lib/download";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";
import { Textarea } from "@/components/ui/textarea";
import { DataTable, type Column } from "@/components/app/data-table";
import { LongText } from "@/components/app/long-text";
import { Money } from "@/components/app/money";
import { PageHeader } from "@/components/app/page-header";
import { PdfDialog, type PdfTarget } from "@/components/app/pdf-dialog";
import { useTouchViewer } from "@/components/app/pdf-viewer";
import { cn } from "@/lib/utils";
import { MONTH_NAMES, RunStatusBadge, type PayrollRun } from "../shared";

type Payslip = {
  id: string;
  employee_id: string;
  employee_name: string;
  gross: string;
  irpf_amount: string;
  cass_employee: string;
  cass_employer: string;
  net: string;
  document_id: string | null;
  notes: string | null;
};

type RunDetail = PayrollRun & { payslips: Payslip[] };

export default function PayrollRunPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);

  const [run, setRun] = useState<RunDetail | null>(null);
  const [acting, setActing] = useState(false);
  const [generatingId, setGeneratingId] = useState<string | null>(null);
  const [uploadingId, setUploadingId] = useState<string | null>(null);
  const [editing, setEditing] = useState<Payslip | null>(null);
  const [pdf, setPdf] = useState<PdfTarget>(null);
  const touch = useTouchViewer();

  const refresh = useCallback(() => {
    api<RunDetail>(`/payroll/runs/${id}`).then(setRun).catch(console.error);
  }, [id]);

  useEffect(refresh, [refresh]);

  async function runAction(action: "confirm" | "unconfirm" | "mark-paid", successMsg: string) {
    setActing(true);
    try {
      await post(`/payroll/runs/${id}/${action}`);
      toast.success(successMsg);
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setActing(false);
    }
  }

  // Generated payslip PDF: fetch first so a 422 (e.g. WeasyPrint missing in
  // local dev) surfaces as a toast instead of an error page. Desktop opens the
  // blob in a new tab, where the browser's own viewer prints and downloads. A
  // phone shows it in the shared viewer: window.open() after an await is
  // blocked as a popup on iOS.
  async function openGeneratedPdf(payslip: Payslip) {
    setGeneratingId(payslip.id);
    try {
      const res = await api<Response>(`/payroll/payslips/${payslip.id}/pdf`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      if (!touch) {
        window.open(url, "_blank");
        // Release the blob once the new tab has had time to load it.
        setTimeout(() => URL.revokeObjectURL(url), 60_000);
        return;
      }
      setPdf({
        url,
        title: `Nómina ${payslip.employee_name}`,
        filename:
          filenameFromDisposition(res.headers.get("content-disposition")) ??
          `nomina-${payslip.employee_name}.pdf`,
      });
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error generando la nómina");
    } finally {
      setGeneratingId(null);
    }
  }

  function closePdf() {
    if (pdf?.url.startsWith("blob:")) URL.revokeObjectURL(pdf.url);
    setPdf(null);
  }

  // Uploaded payslip. The endpoint answers as an attachment, which desktop
  // browsers download from a new tab; a phone gets it in the viewer, where
  // "Guardar" opens the share sheet.
  function openUploaded(payslip: Payslip) {
    const url = `/api/payroll/payslips/${payslip.id}/document`;
    if (touch) setPdf({ url, title: `Nómina ${payslip.employee_name}` });
    else window.open(url, "_blank");
  }

  async function uploadDocument(payslip: Payslip, file: File) {
    setUploadingId(payslip.id);
    try {
      const form = new FormData();
      form.append("file", file);
      await api(`/payroll/payslips/${payslip.id}/upload`, { method: "POST", body: form });
      toast.success("Nómina subida");
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error subiendo el archivo");
    } finally {
      setUploadingId(null);
    }
  }

  // Narrow desktops keep employee, net and the PDF buttons; gross and the
  // withholdings move into the employee's info tooltip until lg/xl.
  const columns: Column<Payslip>[] = [
    {
      key: "employee_name",
      label: "Empleado",
      render: (payslip) => (
        <div className="font-medium">
          <LongText
            text={payslip.employee_name}
            className="max-w-32 lg:max-w-40 xl:max-w-56 2xl:max-w-72"
          />
        </div>
      ),
    },
    {
      key: "gross",
      label: "Bruto",
      className: "text-right",
      showFrom: "lg",
      render: (payslip) => <Money value={payslip.gross} />,
    },
    {
      key: "irpf_amount",
      label: "IRPF",
      className: "text-right",
      showFrom: "lg",
      render: (payslip) => <Money value={payslip.irpf_amount} />,
    },
    {
      key: "cass_employee",
      label: "CASS empl.",
      className: "text-right",
      showFrom: "xl",
      render: (payslip) => <Money value={payslip.cass_employee} />,
    },
    {
      key: "cass_employer",
      label: "CASS empresa",
      className: "text-right",
      showFrom: "xl",
      render: (payslip) => <Money value={payslip.cass_employer} />,
    },
    {
      key: "net",
      label: "Neto",
      className: "text-right",
      render: (payslip) => <Money value={payslip.net} className="font-medium" />,
    },
    {
      key: "pdf",
      label: "Nómina PDF",
      className: "text-right",
      render: (payslip) => (
        // Stop propagation so the row click (edit) does not fire from the buttons.
        // One line of buttons: the column hugs them instead of wrapping into tall rows.
        <span className="flex items-center justify-end gap-1" onClick={(e) => e.stopPropagation()}>
          <Button
            variant="outline"
            size="sm"
            disabled={generatingId === payslip.id}
            onClick={() => openGeneratedPdf(payslip)}
          >
            {generatingId === payslip.id ? "Generando…" : "Generar"}
          </Button>
          <Button variant="outline" size="sm" asChild>
            <label
              className={cn(
                "cursor-pointer",
                uploadingId === payslip.id && "pointer-events-none opacity-50",
              )}
            >
              {uploadingId === payslip.id ? "Subiendo…" : "Subir"}
              <input
                type="file"
                accept="application/pdf"
                className="sr-only"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (file) uploadDocument(payslip, file);
                }}
              />
            </label>
          </Button>
          {payslip.document_id && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => openUploaded(payslip)}
            >
              Ver
            </Button>
          )}
        </span>
      ),
    },
  ];

  const totals = (run?.payslips ?? []).reduce(
    (acc, payslip) => ({
      gross: acc.gross + Number(payslip.gross),
      irpf: acc.irpf + Number(payslip.irpf_amount),
      cassEmployee: acc.cassEmployee + Number(payslip.cass_employee),
      cassEmployer: acc.cassEmployer + Number(payslip.cass_employer),
      net: acc.net + Number(payslip.net),
    }),
    { gross: 0, irpf: 0, cassEmployee: 0, cassEmployer: 0, net: 0 },
  );

  const title = run ? `Nómina ${MONTH_NAMES[run.month - 1]} ${run.year}` : "Nómina";

  return (
    <div>
      <PageHeader
        backHref="/payroll"
        title={title}
        description={
          run
            ? `${run.payslips.length} empleado${run.payslips.length === 1 ? "" : "s"}` +
              (run.confirmed_at ? ` · Contabilizada el ${run.confirmed_at.slice(0, 10)}` : "")
            : undefined
        }
        actions={
          run ? (
            <>
              <RunStatusBadge status={run.status} />
              {run.status === "draft" && (
                <Button
                  onClick={() =>
                    runAction("confirm", "Nómina contabilizada: asiento contable creado")
                  }
                  disabled={acting}
                >
                  Contabilizar
                </Button>
              )}
              {run.status === "confirmed" && (
                <>
                  <Button
                    variant="outline"
                    onClick={() => runAction("unconfirm", "Nómina descontabilizada")}
                    disabled={acting}
                  >
                    Descontabilizar
                  </Button>
                  <Button
                    onClick={() => runAction("mark-paid", "Nómina marcada como pagada")}
                    disabled={acting}
                  >
                    Marcar pagada
                  </Button>
                </>
              )}
            </>
          ) : undefined
        }
      />

      <DataTable
        columns={columns}
        rows={run?.payslips ?? []}
        loading={run === null}
        onRowClick={run?.status === "draft" ? (payslip) => setEditing(payslip) : undefined}
        emptyText="Sin nóminas de empleados"
        footer={
          run && run.payslips.length > 0 ? (
            <div className="flex flex-wrap items-center gap-x-6 gap-y-1">
              <span>Totales</span>
              <span className="text-muted-foreground">
                Bruto <Money value={totals.gross} className="text-foreground" />
              </span>
              <span className="text-muted-foreground">
                IRPF <Money value={totals.irpf} className="text-foreground" />
              </span>
              <span className="text-muted-foreground">
                CASS empl. <Money value={totals.cassEmployee} className="text-foreground" />
              </span>
              <span className="text-muted-foreground">
                CASS empresa <Money value={totals.cassEmployer} className="text-foreground" />
              </span>
              <span className="ml-auto text-muted-foreground">
                Neto <Money value={totals.net} className="font-semibold text-foreground" />
              </span>
            </div>
          ) : undefined
        }
      />

      {run?.status === "draft" && (
        <p className="mt-2 text-xs text-muted-foreground">
          Haz clic en una fila para editar los importes.
        </p>
      )}

      <PdfDialog target={pdf} onClose={closePdf} />

      {editing && (
        <PayslipDialog
          runId={id}
          payslip={editing}
          onClose={(saved) => {
            setEditing(null);
            if (saved) refresh();
          }}
        />
      )}
    </div>
  );
}

// --- Edit payslip dialog (draft runs only) -----------------------------------

function PayslipDialog({
  runId,
  payslip,
  onClose,
}: {
  runId: string;
  payslip: Payslip;
  onClose: (saved: boolean) => void;
}) {
  const [form, setForm] = useState({
    gross: String(payslip.gross),
    irpf_amount: String(payslip.irpf_amount),
    cass_employee: String(payslip.cass_employee),
    cass_employer: String(payslip.cass_employer),
    notes: payslip.notes ?? "",
  });
  const [saving, setSaving] = useState(false);

  function set<K extends keyof typeof form>(key: K, value: string) {
    setForm((prev) => ({ ...prev, [key]: value }));
  }

  // Preview only: employer CASS is a company cost, not an employee deduction.
  // The server recomputes the definitive net on save.
  const netPreview =
    (Number(form.gross) || 0) - (Number(form.irpf_amount) || 0) - (Number(form.cass_employee) || 0);

  async function save() {
    setSaving(true);
    try {
      await put(`/payroll/runs/${runId}/payslips/${payslip.id}`, {
        gross: Number(form.gross) || 0,
        irpf_amount: Number(form.irpf_amount) || 0,
        cass_employee: Number(form.cass_employee) || 0,
        cass_employer: Number(form.cass_employer) || 0,
        notes: form.notes.trim() || null,
      });
      toast.success("Nómina actualizada");
      onClose(true);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={() => onClose(false)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{payslip.employee_name}</DialogTitle>
        </DialogHeader>
        <div className="space-y-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label>Bruto (€)</Label>
              <Input
                type="number"
                step="0.01"
                min="0"
                value={form.gross}
                onChange={(e) => set("gross", e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>IRPF (€)</Label>
              <Input
                type="number"
                step="0.01"
                min="0"
                value={form.irpf_amount}
                onChange={(e) => set("irpf_amount", e.target.value)}
              />
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label>CASS empleado (€)</Label>
              <Input
                type="number"
                step="0.01"
                min="0"
                value={form.cass_employee}
                onChange={(e) => set("cass_employee", e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>CASS empresa (€)</Label>
              <Input
                type="number"
                step="0.01"
                min="0"
                value={form.cass_employer}
                onChange={(e) => set("cass_employer", e.target.value)}
              />
            </div>
          </div>
          <div className="space-y-1">
            <Label>Notas</Label>
            <Textarea
              rows={2}
              value={form.notes}
              onChange={(e) => set("notes", e.target.value)}
            />
          </div>
          <Separator />
          <div className="flex items-center justify-between text-sm">
            <span className="font-medium">Neto estimado</span>
            <span className="font-semibold tabular-nums">{formatMoney(netPreview)}</span>
          </div>
          <p className="text-xs text-muted-foreground">
            El neto definitivo lo recalcula el servidor al guardar. La CASS empresa es coste de la
            empresa y no se descuenta del neto.
          </p>
          <Button className="w-full" onClick={save} disabled={saving}>
            {saving ? "Guardando…" : "Guardar cambios"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
