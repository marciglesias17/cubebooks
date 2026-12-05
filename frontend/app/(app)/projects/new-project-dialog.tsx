"use client";

// Create a project with the few fields that matter up front; everything else
// (team, budget, board) is edited from the project sheet afterwards.

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { api, post, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { BILLING_OPTIONS, type BillingMode, type ProjectDetail } from "./shared";

type ContactOption = { id: string; legal_name: string };

const NO_CONTACT = "__none__";

export function NewProjectDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const router = useRouter();
  const [contacts, setContacts] = useState<ContactOption[]>([]);
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [contactId, setContactId] = useState(NO_CONTACT);
  const [billingMode, setBillingMode] = useState<BillingMode>("hourly");
  const [hourlyRate, setHourlyRate] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    api<ContactOption[]>("/contacts?kind=customer")
      .then(setContacts)
      .catch(() => setContacts([]));
  }, [open]);

  async function submit() {
    if (!name.trim()) {
      toast.error("El proyecto necesita un nombre");
      return;
    }
    setSaving(true);
    try {
      const created = await post<ProjectDetail>("/projects", {
        name: name.trim(),
        code: code.trim() || null,
        contact_id: contactId === NO_CONTACT ? null : contactId,
        billing_mode: billingMode,
        hourly_rate: hourlyRate === "" ? null : hourlyRate,
      });
      toast.success("Proyecto creado");
      onOpenChange(false);
      router.push(`/projects/${created.id}`);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error creando el proyecto");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Nuevo proyecto</DialogTitle>
        </DialogHeader>
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="grid gap-2 sm:col-span-2">
            <Label htmlFor="project-name">Nombre</Label>
            <Input
              id="project-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Rediseño web"
              autoFocus
            />
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="project-code">Código</Label>
            <Input
              id="project-code"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="Opcional"
            />
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="project-contact">Cliente</Label>
            <Select value={contactId} onValueChange={setContactId}>
              <SelectTrigger id="project-contact" className="w-full">
                <SelectValue placeholder="Sin cliente" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={NO_CONTACT}>Sin cliente (interno)</SelectItem>
                {contacts.map((contact) => (
                  <SelectItem key={contact.id} value={contact.id}>
                    {contact.legal_name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="project-billing">Facturación</Label>
            <Select
              value={billingMode}
              onValueChange={(value) => setBillingMode(value as BillingMode)}
            >
              <SelectTrigger id="project-billing" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {BILLING_OPTIONS.map((option) => (
                  <SelectItem key={option.value} value={option.value}>
                    {option.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="project-rate">Tarifa por hora</Label>
            <Input
              id="project-rate"
              type="number"
              min="0"
              step="0.01"
              value={hourlyRate}
              onChange={(e) => setHourlyRate(e.target.value)}
              placeholder="0,00"
              disabled={billingMode === "non_billable"}
            />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancelar
          </Button>
          <Button onClick={submit} disabled={saving}>
            {saving ? "Creando…" : "Crear proyecto"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
