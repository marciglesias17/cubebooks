"use client";

// Full-page service editor, shared by /services/new and /services/[id].
// Sends the same payloads as the old list dialog: POST /services on create
// and PUT /services/{id} (full replace) on edit.

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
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
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { DraftNotice } from "@/components/app/draft-notice";
import { PageHeader } from "@/components/app/page-header";
import { useFormDraft } from "@/hooks/use-form-draft";
import type { Service } from "@/components/app/service-picker";

// --- Types ---------------------------------------------------------------------

type Tax = { id: string; name: string; rate: string; is_default: boolean };

type Category = { id: string; name: string; kind?: string; account_code?: string | null };

// Radix Select items cannot have an empty value, so null maps to a sentinel.
const NONE = "__none__";

/** Render a category as "account_code · name" when a code exists. */
function categoryLabel(category: Category): string {
  return category.account_code ? `${category.account_code} · ${category.name}` : category.name;
}

// --- Editor ----------------------------------------------------------------------

export function ServiceEditor({ serviceId }: { serviceId?: string }) {
  const isEdit = serviceId !== undefined;
  const router = useRouter();

  const [taxes, setTaxes] = useState<Tax[]>([]);
  const [categories, setCategories] = useState<Category[]>([]);
  const [service, setService] = useState<Service | null>(null);
  const [loading, setLoading] = useState(isEdit);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({
    code: "",
    name: "",
    description: "",
    unit_price: "",
    tax_id: NONE,
    category_id: NONE,
    active: true,
  });

  function update(patch: Partial<typeof form>) {
    setForm((f) => ({ ...f, ...patch }));
  }

  // Catalogs. Services are revenue items: only income categories apply.
  useEffect(() => {
    api<Tax[]>("/catalog/taxes").then(setTaxes).catch(console.error);
    api<Category[]>("/catalog/categories?kind=income").then(setCategories).catch(console.error);
  }, []);

  // Edit mode: load the service and seed the form. `loading` starts as true
  // for edits, so no synchronous state reset is needed here.
  useEffect(() => {
    if (!serviceId) return;
    // The effect runs twice in StrictMode: the answer of the cancelled run
    // must not land late and wipe a draft restored in between.
    let cancelled = false;
    api<Service>(`/services/${serviceId}`)
      .then((data) => {
        if (cancelled) return;
        setService(data);
        setForm({
          code: data.code ?? "",
          name: data.name,
          description: data.description ?? "",
          unit_price: String(data.unit_price),
          tax_id: data.tax_id ?? NONE,
          category_id: data.category_id ?? NONE,
          active: data.active,
        });
      })
      .catch((err) => {
        if (cancelled) return;
        toast.error(err instanceof ApiError ? err.message : "Error cargando el servicio");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [serviceId]);

  // Local draft: what is typed survives a tab tap, the back gesture or iOS
  // dropping the app in the background.
  const draft = useFormDraft({
    type: "service",
    id: serviceId,
    state: form,
    ready: isEdit ? !loading && service !== null : true,
    restore: (saved) => setForm((prev) => ({ ...prev, ...saved })),
  });

  function payload(overrides: { active?: boolean } = {}) {
    return {
      code: form.code.trim() || null,
      name: form.name.trim(),
      description: form.description.trim() || null,
      unit_price: form.unit_price || "0",
      tax_id: form.tax_id === NONE ? null : form.tax_id,
      category_id: form.category_id === NONE ? null : form.category_id,
      active: overrides.active ?? form.active,
    };
  }

  async function save() {
    setSaving(true);
    try {
      if (isEdit) {
        await put(`/services/${serviceId}`, payload());
        toast.success("Servicio actualizado");
      } else {
        await post("/services", payload());
        toast.success("Servicio creado");
      }
      draft.clear();
      router.push("/services");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
      setSaving(false);
    }
  }

  async function archive() {
    try {
      await post(`/services/${serviceId}/archive`);
      toast.success("Servicio archivado");
      draft.clear();
      router.push("/services");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  async function reactivate() {
    // PUT replaces the whole service: resend the form with active back on.
    try {
      await put(`/services/${serviceId}`, payload({ active: true }));
      toast.success("Servicio reactivado");
      draft.clear();
      router.push("/services");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  // ---- Render ----

  if (isEdit && loading && service === null) {
    return (
      <div className="mx-auto max-w-2xl space-y-4">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-96 w-full" />
      </div>
    );
  }

  if (isEdit && !loading && service === null) {
    return (
      <div className="mx-auto max-w-2xl">
        <PageHeader backHref="/services" title="Servicio no encontrado" />
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-2xl">
      <PageHeader
        backHref="/services"
        title={isEdit ? (service?.name ?? "Servicio") : "Nuevo servicio"}
        description={
          isEdit
            ? "Edita el servicio del catálogo"
            : "Añade un producto o servicio a tu catálogo"
        }
        actions={
          <>
            {isEdit &&
              service &&
              (service.active ? (
                <Button variant="outline" onClick={archive}>
                  Archivar
                </Button>
              ) : (
                <Button variant="outline" onClick={reactivate}>
                  Reactivar
                </Button>
              ))}
            <Button onClick={save} disabled={!form.name.trim() || saving}>
              {saving ? "Guardando…" : "Guardar"}
            </Button>
          </>
        }
      />

      <DraftNotice draft={draft} />

      <Card>
        <CardContent className="space-y-4">
          <div className="grid grid-cols-[7rem_1fr] gap-3">
            <div className="space-y-1">
              <Label htmlFor="service-code">Código</Label>
              <Input
                id="service-code"
                placeholder="SKU"
                value={form.code}
                onChange={(e) => update({ code: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="service-name">Nombre *</Label>
              <Input
                id="service-name"
                autoFocus={!isEdit}
                placeholder="Nombre del servicio"
                value={form.name}
                onChange={(e) => update({ name: e.target.value })}
              />
            </div>
          </div>

          <div className="space-y-1">
            <Label htmlFor="service-description">Descripción</Label>
            <Textarea
              id="service-description"
              rows={3}
              placeholder="Texto adicional para la línea de factura"
              value={form.description}
              onChange={(e) => update({ description: e.target.value })}
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label htmlFor="service-price">Precio</Label>
              <AmountInput
                id="service-price"
                allowNegative
                placeholder="0,00"
                value={form.unit_price}
                onValueChange={(v) => update({ unit_price: v })}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="service-tax">Impuesto</Label>
              <Select value={form.tax_id} onValueChange={(v) => update({ tax_id: v })}>
                <SelectTrigger id="service-tax" className="w-full">
                  <SelectValue placeholder="Sin impuesto" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={NONE}>Sin impuesto</SelectItem>
                  {taxes.map((tax) => (
                    <SelectItem key={tax.id} value={tax.id}>
                      {tax.name} ({tax.rate}%)
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="space-y-1">
            <Label htmlFor="service-category">Categoría de ingreso</Label>
            <Select value={form.category_id} onValueChange={(v) => update({ category_id: v })}>
              <SelectTrigger id="service-category" className="w-full">
                <SelectValue placeholder="Sin categoría" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={NONE}>Sin categoría</SelectItem>
                {categories.map((category) => (
                  <SelectItem key={category.id} value={category.id}>
                    {categoryLabel(category)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {isEdit && (
            <div className="flex items-center gap-2 pt-1">
              <Switch
                id="service-active"
                checked={form.active}
                onCheckedChange={(checked) => update({ active: checked })}
              />
              <Label htmlFor="service-active">Activo</Label>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
