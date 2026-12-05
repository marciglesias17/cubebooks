"use client";

// Project settings: the full record (a PUT replaces it, so every field travels)
// plus the team and their rates, which is what the hours phase bills against.

import { useEffect, useState } from "react";
import { Trash2, UserPlus } from "lucide-react";
import { toast } from "sonner";
import { api, post, put, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { AmountInput } from "@/components/ui/amount-input";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { DraftNotice } from "@/components/app/draft-notice";
import { useFormDraft } from "@/hooks/use-form-draft";
import {
  BILLING_OPTIONS,
  STATUS_OPTIONS,
  type BillingMode,
  type Employee,
  toInputNumber,
  type ProjectStatus,
  type ProjectTabProps,
} from "./shared";

type ContactOption = { id: string; legal_name: string };

const NO_CONTACT = "__none__";

export function ProjectSettingsTab({ project, refresh }: ProjectTabProps) {
  const [form, setForm] = useState({
    name: project.name,
    code: project.code ?? "",
    description: project.description ?? "",
    contact_id: project.contact_id ?? NO_CONTACT,
    status: project.status,
    billing_mode: project.billing_mode,
    currency: project.currency,
    hourly_rate: toInputNumber(project.hourly_rate),
    budget_amount: toInputNumber(project.budget_amount),
    budget_hours: toInputNumber(project.budget_hours),
    start_date: project.start_date ?? "",
    due_date: project.due_date ?? "",
    notes: project.notes ?? "",
  });
  const [contacts, setContacts] = useState<ContactOption[]>([]);
  const [employees, setEmployees] = useState<Employee[]>([]);
  const [saving, setSaving] = useState(false);
  const [newMember, setNewMember] = useState("");
  const [newRate, setNewRate] = useState("");
  const [newCost, setNewCost] = useState("");

  useEffect(() => {
    api<ContactOption[]>("/contacts?kind=customer")
      .then(setContacts)
      .catch(() => setContacts([]));
    api<Employee[]>("/payroll/employees")
      .then(setEmployees)
      .catch(() => setEmployees([]));
  }, []);

  function patch<K extends keyof typeof form>(key: K, value: (typeof form)[K]) {
    setForm((current) => ({ ...current, [key]: value }));
  }

  // Local draft of the project record (not of the add-member row): switching
  // tab unmounts this form, and on a phone so does the tab bar.
  const draft = useFormDraft({
    type: "project-settings",
    id: project.id,
    state: form,
    ready: true,
    restore: (saved) => setForm((current) => ({ ...current, ...saved })),
  });

  async function save() {
    setSaving(true);
    try {
      await put(`/projects/${project.id}`, {
        name: form.name,
        code: form.code || null,
        description: form.description || null,
        contact_id: form.contact_id === NO_CONTACT ? null : form.contact_id,
        status: form.status,
        billing_mode: form.billing_mode,
        currency: form.currency,
        hourly_rate: form.hourly_rate === "" ? null : form.hourly_rate,
        budget_amount: form.budget_amount === "" ? null : form.budget_amount,
        budget_hours: form.budget_hours === "" ? null : form.budget_hours,
        start_date: form.start_date || null,
        due_date: form.due_date || null,
        notes: form.notes || null,
      });
      toast.success("Proyecto guardado");
      draft.clear();
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error guardando el proyecto");
    } finally {
      setSaving(false);
    }
  }

  async function addMember() {
    if (!newMember) {
      toast.error("Elige un empleado");
      return;
    }
    try {
      await post(`/projects/${project.id}/members`, {
        employee_id: newMember,
        hourly_rate: newRate === "" ? null : newRate,
        hourly_cost: newCost === "" ? null : newCost,
      });
      setNewMember("");
      setNewRate("");
      setNewCost("");
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error añadiendo al equipo");
    }
  }

  async function removeMember(memberId: string) {
    try {
      await api(`/projects/${project.id}/members/${memberId}`, { method: "DELETE" });
      refresh();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error quitando del equipo");
    }
  }

  const available = employees.filter(
    (employee) => !project.members.some((member) => member.employee_id === employee.id),
  );

  return (
    <div className="space-y-4">
      <DraftNotice draft={draft} />
      <Card>
        <CardContent className="grid gap-4 px-4 py-4 sm:grid-cols-2">
          <div className="grid gap-2 sm:col-span-2">
            <Label htmlFor="name">Nombre</Label>
            <Input id="name" value={form.name} onChange={(e) => patch("name", e.target.value)} />
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="code">Código</Label>
            <Input id="code" value={form.code} onChange={(e) => patch("code", e.target.value)} />
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="contact">Cliente</Label>
            <Select value={form.contact_id} onValueChange={(v) => patch("contact_id", v)}>
              <SelectTrigger id="contact" className="w-full">
                <SelectValue />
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
            <Label htmlFor="status">Estado</Label>
            <Select
              value={form.status}
              onValueChange={(v) => patch("status", v as ProjectStatus)}
            >
              <SelectTrigger id="status" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {STATUS_OPTIONS.map((option) => (
                  <SelectItem key={option.value} value={option.value}>
                    {option.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="billing">Facturación</Label>
            <Select
              value={form.billing_mode}
              onValueChange={(v) => patch("billing_mode", v as BillingMode)}
            >
              <SelectTrigger id="billing" className="w-full">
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
            <Label htmlFor="rate">Tarifa por hora</Label>
            <AmountInput
              id="rate"
              value={form.hourly_rate}
              onValueChange={(v) => patch("hourly_rate", v)}
            />
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="budget-amount">Presupuesto (importe)</Label>
            <AmountInput
              id="budget-amount"
              value={form.budget_amount}
              onValueChange={(v) => patch("budget_amount", v)}
            />
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="budget-hours">Presupuesto (horas)</Label>
            <AmountInput
              id="budget-hours"
              value={form.budget_hours}
              onValueChange={(v) => patch("budget_hours", v)}
            />
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="start">Inicio</Label>
            <Input
              id="start"
              type="date"
              value={form.start_date}
              onChange={(e) => patch("start_date", e.target.value)}
            />
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="due">Entrega</Label>
            <Input
              id="due"
              type="date"
              value={form.due_date}
              onChange={(e) => patch("due_date", e.target.value)}
            />
          </div>
          <div className="grid gap-2 sm:col-span-2">
            <Label htmlFor="description">Descripción</Label>
            <Textarea
              id="description"
              value={form.description}
              onChange={(e) => patch("description", e.target.value)}
              rows={3}
            />
          </div>
          <div className="sm:col-span-2">
            <Button onClick={save} disabled={saving}>
              {saving ? "Guardando…" : "Guardar cambios"}
            </Button>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="px-4 py-4">
          <h2 className="text-sm font-semibold">Equipo</h2>
          <p className="mt-0.5 text-xs text-muted-foreground">
            La tarifa del miembro manda sobre la del proyecto al facturar sus horas.
          </p>

          <div className="mt-3 space-y-2">
            {project.members.length === 0 && (
              <p className="text-sm text-muted-foreground">Nadie asignado todavía.</p>
            )}
            {project.members.map((member) => (
              <div
                key={member.id}
                className="flex items-center gap-3 rounded-md border px-3 py-2"
              >
                <span className="min-w-0 flex-1 truncate text-sm">
                  {member.employee_name ?? "—"}
                  {member.role ? (
                    <span className="text-muted-foreground"> · {member.role}</span>
                  ) : null}
                </span>
                <span className="text-sm tabular-nums text-muted-foreground">
                  {member.hourly_rate ? `${Number(member.hourly_rate)} €/h` : "tarifa del proyecto"}
                  {member.hourly_cost
                    ? ` · coste ${Number(member.hourly_cost)} €/h`
                    : ""}
                </span>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label="Quitar del equipo"
                  onClick={() => removeMember(member.id)}
                >
                  <Trash2 className="size-4" />
                </Button>
              </div>
            ))}
          </div>

          <div className="mt-3 flex flex-wrap items-end gap-2">
            <div className="grid min-w-48 flex-1 gap-2">
              <Label htmlFor="new-member">Añadir empleado</Label>
              <Select value={newMember} onValueChange={setNewMember}>
                <SelectTrigger id="new-member" className="w-full">
                  <SelectValue placeholder="Elige un empleado" />
                </SelectTrigger>
                <SelectContent>
                  {available.map((employee) => (
                    <SelectItem key={employee.id} value={employee.id}>
                      {employee.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid w-32 gap-2">
              <Label htmlFor="new-rate">Tarifa</Label>
              <AmountInput
                id="new-rate"
                value={newRate}
                onValueChange={setNewRate}
                placeholder="€/h"
              />
            </div>
            <div className="grid w-32 gap-2">
              <Label htmlFor="new-cost">Coste</Label>
              <AmountInput
                id="new-cost"
                value={newCost}
                onValueChange={setNewCost}
                placeholder="€/h"
              />
            </div>
            <Button variant="outline" onClick={addMember}>
              <UserPlus className="size-4" />
              Añadir
            </Button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
