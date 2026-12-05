"use client";

import { useState } from "react";
import { toast } from "sonner";
import { ApiError, post } from "@/lib/api";
import { cn } from "@/lib/utils";
import {
  categoryNameKey, fetchCategories, type CategoryKind, type CategoryLite,
} from "@/lib/categories";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

// Phones: anchor the dialog to the top so the on-screen keyboard does not
// cover it, and let it scroll when the visible viewport gets short.
export const MOBILE_DIALOG_CLASS =
  "max-md:top-4 max-md:translate-y-0 max-h-[calc(100dvh-2rem)] overflow-y-auto";

// 44px touch targets on phones; the kit's buttons and inputs are 32px.
export const TOUCH_CLASS = "max-md:h-11";

/** Segmented "Gasto / Ingreso" control. */
export function KindToggle({
  value, onChange, disabledKind,
}: {
  value: CategoryKind;
  onChange: (kind: CategoryKind) => void;
  // Option that cannot be picked (the caller explains why next to it).
  disabledKind?: CategoryKind | null;
}) {
  const options: { kind: CategoryKind; label: string }[] = [
    { kind: "expense", label: "Gasto" },
    { kind: "income", label: "Ingreso" },
  ];
  return (
    <div className="grid grid-cols-2 gap-1 rounded-lg bg-muted p-1" role="group" aria-label="Tipo">
      {options.map((option) => {
        const active = option.kind === value;
        return (
          <button
            key={option.kind}
            type="button"
            aria-pressed={active}
            disabled={option.kind === disabledKind}
            onClick={() => onChange(option.kind)}
            className={cn(
              "min-h-11 rounded-md px-3 text-sm font-medium transition-colors outline-none md:min-h-8",
              "focus-visible:ring-3 focus-visible:ring-ring/50",
              "disabled:cursor-not-allowed disabled:opacity-50",
              active
                ? "bg-background text-foreground shadow-sm"
                : "text-muted-foreground",
            )}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

type CreateProps = {
  // Known categories, for the live duplicate check.
  categories: CategoryLite[];
  defaultKind: CategoryKind;
  onCreated: (category: CategoryLite) => void;
  // The user chose the existing category the name collides with.
  onUseExisting: (category: CategoryLite) => void;
  // The server reported a duplicate the list did not have: here is the list
  // fetched again, for the caller to replace its own.
  onRefreshed?: (categories: CategoryLite[]) => void;
};

/** Quick "new category" dialog opened from a picker: name and kind only. */
export function CategoryCreateDialog({
  open, onOpenChange, ...form
}: CreateProps & { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent showCloseButton={false} className={MOBILE_DIALOG_CLASS}>
        {/* The content only mounts while open, so the form state starts clean. */}
        <CreateForm {...form} onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}

function CreateForm({
  categories, defaultKind, onCreated, onUseExisting, onRefreshed, onClose,
}: CreateProps & { onClose: () => void }) {
  const [name, setName] = useState("");
  const [kind, setKind] = useState<CategoryKind>(defaultKind);
  const [saving, setSaving] = useState(false);
  // Duplicate reported by the server (the local list was stale).
  const [serverError, setServerError] = useState<string | null>(null);
  // List fetched again after such a duplicate; it outranks the prop, which the
  // caller may not update.
  const [refreshed, setRefreshed] = useState<CategoryLite[] | null>(null);

  const key = categoryNameKey(name);
  const known = refreshed ?? categories;
  const existing = key ? known.find((c) => categoryNameKey(c.name) === key) : undefined;

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    // Submitted from a portal: keep it from reaching a form around the picker.
    event.stopPropagation();
    if (!key || existing || saving) return;
    setSaving(true);
    try {
      const created = await post<CategoryLite>("/catalog/categories", {
        name: name.trim(), kind,
      });
      toast.success(`Categoría «${created.name}» creada`);
      onClose();
      onCreated({ id: created.id, name: created.name, kind: created.kind });
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        // Someone created it elsewhere after this screen loaded. With a fresh
        // list the duplicate check finds it and offers to use it; the message
        // stays as a fallback for a conflict the list does not explain.
        setServerError(err.message);
        try {
          const list = await fetchCategories();
          setRefreshed(list);
          onRefreshed?.(list);
        } catch (refreshError) {
          console.error(refreshError);
        }
      } else {
        toast.error(err instanceof ApiError ? err.message : "Error");
      }
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={submit} className="grid gap-4">
      <DialogHeader>
        <DialogTitle>Nueva categoría</DialogTitle>
        <DialogDescription className="sr-only">
          Crea una categoría para clasificar tus movimientos.
        </DialogDescription>
      </DialogHeader>
      <div className="space-y-3">
        <div className="space-y-1">
          <Label htmlFor="category-create-name">Nombre</Label>
          <Input
            id="category-create-name"
            autoFocus
            maxLength={100}
            enterKeyHint="done"
            autoComplete="off"
            className={cn("text-base md:text-sm", TOUCH_CLASS)}
            value={name}
            aria-invalid={Boolean(existing || serverError) || undefined}
            onChange={(e) => { setName(e.target.value); setServerError(null); }}
          />
          {existing ? (
            <div className="flex flex-wrap items-center gap-2 text-sm" role="status">
              <span className="text-destructive">Ya existe «{existing.name}».</span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className={TOUCH_CLASS}
                onClick={() => { onClose(); onUseExisting(existing); }}
              >
                Usar «{existing.name}»
              </Button>
            </div>
          ) : serverError ? (
            <p className="text-sm text-destructive" role="status">{serverError}</p>
          ) : null}
        </div>
        <div className="space-y-1">
          <Label>Tipo</Label>
          <KindToggle value={kind} onChange={setKind} />
        </div>
      </div>
      <DialogFooter>
        <Button type="button" variant="outline" className={TOUCH_CLASS} onClick={onClose}>
          Cancelar
        </Button>
        <Button
          type="submit"
          className={TOUCH_CLASS}
          disabled={!key || Boolean(existing) || Boolean(serverError) || saving}
        >
          {saving ? "Creando…" : "Crear categoría"}
        </Button>
      </DialogFooter>
    </form>
  );
}
