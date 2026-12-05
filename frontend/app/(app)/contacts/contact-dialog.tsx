"use client";

// Holded-style tabbed create/edit contact dialog, shared by the contacts
// list (create) and the contact detail page (edit). Also home of the Contact
// type and kind labels used across the contacts pages.

import { useEffect, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { api, post, put, ApiError } from "@/lib/api";
import { cn } from "@/lib/utils";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { CountrySelect } from "@/components/app/country-select";
import { PaymentMethodSelect } from "@/components/app/payment-method-select";
import { PhoneInput } from "@/components/app/phone-input";
import { TagsInput } from "@/components/app/tags-input";

// --- Types -------------------------------------------------------------------

export type Contact = {
  id: string;
  kind: "customer" | "supplier" | "both";
  legal_name: string;
  trade_name: string | null;
  tax_id: string | null;
  vat_number: string | null;
  is_company: boolean;
  country: string;
  address: string | null;
  city: string | null;
  postal_code: string | null;
  province: string | null;
  email: string | null;
  phone: string | null;
  mobile: string | null;
  website: string | null;
  tags: string[] | null;
  payment_method: string | null;
  iban: string | null;
  payment_terms_days: number;
  default_tax_id: string | null;
  default_category_id: string | null;
  language: string;
  currency: string;
  notes: string | null;
  archived_at: string | null;
};

type Tax = { id: string; name: string; rate: string; is_default: boolean };

type Category = {
  id: string;
  name: string;
  kind?: string;
  account_code?: string | null;
};

// --- Constants -----------------------------------------------------------------

export const KIND_LABEL: Record<Contact["kind"], string> = {
  customer: "Cliente",
  supplier: "Proveedor",
  both: "Ambos",
};

const LANGUAGES = [
  { value: "es", label: "Español" },
  { value: "ca", label: "Català" },
  { value: "en", label: "English" },
  { value: "fr", label: "Français" },
];

// Radix Select items cannot have an empty value, so null maps to a sentinel.
const NONE = "__none__";

/** Render a category as "account_code · name" when a code exists. */
export function categoryLabel(category: Category): string {
  return category.account_code
    ? `${category.account_code} · ${category.name}`
    : category.name;
}

// --- Create / edit dialog ------------------------------------------------------

/** Small labeled form field wrapper to keep the dialog grids compact. */
function Field({
  label,
  children,
  className,
}: {
  label: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("space-y-1", className)}>
      <Label>{label}</Label>
      {children}
    </div>
  );
}

export function ContactDialog({
  contact,
  onClose,
}: {
  contact: Contact | null;
  onClose: (saved: boolean) => void;
}) {
  const isEdit = contact !== null;
  const [taxes, setTaxes] = useState<Tax[]>([]);
  const [categories, setCategories] = useState<Category[]>([]);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({
    kind: contact?.kind ?? "customer",
    legal_name: contact?.legal_name ?? "",
    trade_name: contact?.trade_name ?? "",
    tax_id: contact?.tax_id ?? "",
    vat_number: contact?.vat_number ?? "",
    is_company: contact?.is_company ?? true,
    country: contact?.country ?? "AD",
    address: contact?.address ?? "",
    city: contact?.city ?? "",
    postal_code: contact?.postal_code ?? "",
    province: contact?.province ?? "",
    email: contact?.email ?? "",
    phone: contact?.phone ?? "",
    mobile: contact?.mobile ?? "",
    website: contact?.website ?? "",
    tags: contact?.tags ?? [],
    payment_method: contact?.payment_method ?? NONE,
    iban: contact?.iban ?? "",
    payment_terms_days: String(contact?.payment_terms_days ?? 30),
    default_tax_id: contact?.default_tax_id ?? NONE,
    default_category_id: contact?.default_category_id ?? NONE,
    language: contact?.language ?? "es",
    currency: contact?.currency ?? "EUR",
    notes: contact?.notes ?? "",
  });

  function update(patch: Partial<typeof form>) {
    setForm((f) => ({ ...f, ...patch }));
  }

  useEffect(() => {
    api<Tax[]>("/catalog/taxes").then(setTaxes).catch(console.error);
    api<Category[]>("/catalog/categories").then(setCategories).catch(console.error);
  }, []);

  async function save() {
    // PUT replaces the whole contact: send every ContactIn field.
    const payload = {
      kind: form.kind,
      legal_name: form.legal_name.trim(),
      trade_name: form.trade_name.trim() || null,
      tax_id: form.tax_id.trim() || null,
      vat_number: form.vat_number.trim() || null,
      is_company: form.is_company,
      country: form.country.trim().toUpperCase() || "AD",
      address: form.address.trim() || null,
      city: form.city.trim() || null,
      postal_code: form.postal_code.trim() || null,
      province: form.province.trim() || null,
      email: form.email.trim() || null,
      phone: form.phone.trim() || null,
      mobile: form.mobile.trim() || null,
      website: form.website.trim() || null,
      tags: form.tags,
      payment_method: form.payment_method === NONE ? null : form.payment_method,
      iban: form.iban.trim() || null,
      payment_terms_days: Number(form.payment_terms_days) || 0,
      default_tax_id: form.default_tax_id === NONE ? null : form.default_tax_id,
      default_category_id:
        form.default_category_id === NONE ? null : form.default_category_id,
      language: form.language,
      currency: form.currency.trim().toUpperCase() || "EUR",
      notes: form.notes.trim() || null,
    };
    setSaving(true);
    try {
      if (isEdit) {
        await put(`/contacts/${contact.id}`, payload);
        toast.success("Contacto actualizado");
      } else {
        await post("/contacts", payload);
        toast.success("Contacto creado");
      }
      onClose(true);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={() => onClose(false)}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{isEdit ? "Editar contacto" : "Nuevo contacto"}</DialogTitle>
        </DialogHeader>

        {/* Top row: name (big), tax id, company/person segmented toggle */}
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Nombre *" className="min-w-48 flex-1">
            <Input
              autoFocus
              className="h-10 text-base font-medium"
              placeholder="Nombre del contacto"
              value={form.legal_name}
              onChange={(e) => update({ legal_name: e.target.value })}
            />
          </Field>
          <Field label="ID número" className="w-40">
            <Input
              className="h-10"
              placeholder="NRT / NIF"
              value={form.tax_id}
              onChange={(e) => update({ tax_id: e.target.value })}
            />
          </Field>
          {/* Empresa/Persona segmented toggle (is_company) */}
          <div className="inline-flex h-10 shrink-0 items-center gap-0.5 rounded-md border bg-muted/40 p-0.5">
            <button
              type="button"
              aria-pressed={form.is_company}
              onClick={() => update({ is_company: true })}
              className={cn(
                "h-8 rounded-[5px] px-3 text-sm font-medium transition-colors",
                form.is_company
                  ? "bg-primary text-primary-foreground shadow-sm"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              Empresa
            </button>
            <button
              type="button"
              aria-pressed={!form.is_company}
              onClick={() => update({ is_company: false })}
              className={cn(
                "h-8 rounded-[5px] px-3 text-sm font-medium transition-colors",
                !form.is_company
                  ? "bg-primary text-primary-foreground shadow-sm"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              Persona
            </button>
          </div>
        </div>

        <Tabs defaultValue="basic">
          <div className="max-md:overflow-x-auto">
            <TabsList className="w-max min-w-full md:w-full">
              <TabsTrigger value="basic">Básico</TabsTrigger>
              <TabsTrigger value="accounts">Cuentas</TabsTrigger>
              <TabsTrigger value="prefs">Preferencias</TabsTrigger>
              <TabsTrigger value="accounting">Contabilidad</TabsTrigger>
            </TabsList>
          </div>

          <TabsContent value="basic" className="min-h-72 space-y-3 pt-3">
            <Field label="Dirección">
              <Input
                value={form.address}
                onChange={(e) => update({ address: e.target.value })}
              />
            </Field>
            {/* País column widened: the combobox shows flag + country name. */}
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_7rem_1fr_10rem]">
              <Field label="Población">
                <Input value={form.city} onChange={(e) => update({ city: e.target.value })} />
              </Field>
              <Field label="Código postal">
                <Input
                  value={form.postal_code}
                  onChange={(e) => update({ postal_code: e.target.value })}
                />
              </Field>
              <Field label="Provincia">
                <Input
                  value={form.province}
                  onChange={(e) => update({ province: e.target.value })}
                />
              </Field>
              <Field label="País">
                <CountrySelect
                  value={form.country}
                  onChange={(country) => update({ country })}
                />
              </Field>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field label="Nombre comercial">
                <Input
                  value={form.trade_name}
                  onChange={(e) => update({ trade_name: e.target.value })}
                />
              </Field>
              <Field label="Identificación VAT">
                <Input
                  value={form.vat_number}
                  onChange={(e) => update({ vat_number: e.target.value })}
                />
              </Field>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field label="Email">
                <Input
                  type="email"
                  value={form.email}
                  onChange={(e) => update({ email: e.target.value })}
                />
              </Field>
              <Field label="Teléfono">
                <PhoneInput
                  value={form.phone}
                  onChange={(phone) => update({ phone })}
                  defaultCountry={form.country}
                />
              </Field>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field label="Móvil">
                <PhoneInput
                  value={form.mobile}
                  onChange={(mobile) => update({ mobile })}
                  defaultCountry={form.country}
                  placeholder="Móvil"
                />
              </Field>
              <Field label="Website">
                <Input
                  placeholder="https://…"
                  value={form.website}
                  onChange={(e) => update({ website: e.target.value })}
                />
              </Field>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field label="Tags">
                <TagsInput value={form.tags} onChange={(tags) => update({ tags })} />
              </Field>
              <Field label="Tipo">
                <Select
                  value={form.kind}
                  onValueChange={(v) => update({ kind: v as Contact["kind"] })}
                >
                  <SelectTrigger className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="customer">Cliente</SelectItem>
                    <SelectItem value="supplier">Proveedor</SelectItem>
                    <SelectItem value="both">Ambos</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
            </div>
          </TabsContent>

          <TabsContent value="accounts" className="min-h-72 space-y-3 pt-3">
            <Field label="IBAN">
              <Input
                className="tabular-nums"
                placeholder="AD12 0001 …"
                value={form.iban}
                onChange={(e) => update({ iban: e.target.value })}
              />
            </Field>
            <Field label="Moneda" className="w-40">
              <Input
                maxLength={3}
                value={form.currency}
                onChange={(e) => update({ currency: e.target.value.toUpperCase() })}
              />
            </Field>
          </TabsContent>

          <TabsContent value="prefs" className="min-h-72 space-y-3 pt-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field label="Idioma">
                <Select value={form.language} onValueChange={(v) => update({ language: v })}>
                  <SelectTrigger className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {LANGUAGES.map((lang) => (
                      <SelectItem key={lang.value} value={lang.value}>
                        {lang.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
              <Field label="Plazo de pago (días)">
                <Input
                  type="number"
                  min={0}
                  value={form.payment_terms_days}
                  onChange={(e) => update({ payment_terms_days: e.target.value })}
                />
              </Field>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field label="Método de pago">
                {/* Form state keeps the NONE sentinel; the picker speaks "" for empty. */}
                <PaymentMethodSelect
                  value={form.payment_method === NONE ? "" : form.payment_method}
                  onChange={(v) => update({ payment_method: v || NONE })}
                  placeholder="Sin definir"
                />
              </Field>
              <Field label="Impuesto por defecto">
                <Select
                  value={form.default_tax_id}
                  onValueChange={(v) => update({ default_tax_id: v })}
                >
                  <SelectTrigger className="w-full">
                    <SelectValue placeholder="Sin definir" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={NONE}>Sin definir</SelectItem>
                    {taxes.map((tax) => (
                      <SelectItem key={tax.id} value={tax.id}>
                        {tax.name} ({tax.rate}%)
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            </div>
          </TabsContent>

          <TabsContent value="accounting" className="min-h-72 space-y-3 pt-3">
            <Field label="Cuenta por defecto">
              <Select
                value={form.default_category_id}
                onValueChange={(v) => update({ default_category_id: v })}
              >
                <SelectTrigger className="w-full">
                  <SelectValue placeholder="Sin definir" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={NONE}>Sin definir</SelectItem>
                  {categories.map((category) => (
                    <SelectItem key={category.id} value={category.id}>
                      {categoryLabel(category)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
            <Field label="Nota interna">
              <Textarea
                rows={4}
                value={form.notes}
                onChange={(e) => update({ notes: e.target.value })}
              />
            </Field>
          </TabsContent>
        </Tabs>

        <DialogFooter>
          <Button variant="outline" onClick={() => onClose(false)}>
            Cancelar
          </Button>
          <Button onClick={save} disabled={!form.legal_name.trim() || saving}>
            {saving ? "Guardando…" : isEdit ? "Guardar cambios" : "Crear"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
