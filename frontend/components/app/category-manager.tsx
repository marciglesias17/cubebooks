"use client";

import { useCallback, useEffect, useState } from "react";
import { ChevronRightIcon } from "lucide-react";
import { toast } from "sonner";
import { api, ApiError, post, put } from "@/lib/api";
import { cn } from "@/lib/utils";
import {
  categoryNameKey, sortCategories, usageLabel,
  type CategoryKind, type CategoryRow,
} from "@/lib/categories";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import {
  KindToggle, MOBILE_DIALOG_CLASS, TOUCH_CLASS,
} from "@/components/app/category-dialog";

type DeleteResult = {
  deleted: boolean;
  merged_into: string | null;
  moved: { transactions: number };
};

// One dialog whose content switches between the three steps, so going from
// "edit" to "delete" never has two modals fighting over focus.
type DialogState =
  | { mode: "create" }
  | { mode: "edit"; row: CategoryRow }
  | { mode: "delete"; row: CategoryRow };

const SECTIONS: { kind: CategoryKind; title: string; empty: string }[] = [
  { kind: "expense", title: "Gastos", empty: "Sin categorías de gasto" },
  { kind: "income", title: "Ingresos", empty: "Sin categorías de ingreso" },
];

/**
 * Self-contained category administration: list with usage, create, rename,
 * change kind, delete and merge. `onChanged` fires after every successful
 * mutation so the host can refresh whatever shows category names.
 */
export function CategoryManager({ onChanged }: { onChanged: () => void }) {
  // null = still loading
  const [rows, setRows] = useState<CategoryRow[] | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [isPersonal, setIsPersonal] = useState(false);
  const [dialog, setDialog] = useState<DialogState | null>(null);

  const reload = useCallback(() => {
    api<CategoryRow[]>("/catalog/categories/usage")
      .then((res) => {
        setRows(sortCategories(res));
        setLoadError(false);
      })
      .catch((err) => {
        console.error(err);
        setLoadError(true);
      });
  }, []);

  useEffect(() => {
    reload();
    api<{ active_organization_kind: string | null }>("/auth/me")
      .then((me) => setIsPersonal(me.active_organization_kind === "personal"))
      .catch(console.error);
  }, [reload]);

  // After a mutation, or when the server says the list was stale (404/409):
  // close, refresh the list and tell the host.
  function mutated() {
    setDialog(null);
    reload();
    onChanged();
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">
          Las categorías clasifican tus movimientos y alimentan el informe de gastos.
        </p>
        <Button className={TOUCH_CLASS} onClick={() => setDialog({ mode: "create" })}>
          Nueva categoría
        </Button>
      </div>

      {rows === null ? (
        loadError ? (
          <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            No se han podido cargar las categorías.
            <Button variant="outline" className={TOUCH_CLASS} onClick={reload}>
              Reintentar
            </Button>
          </div>
        ) : (
          <div className="space-y-2" aria-busy="true">
            {Array.from({ length: 6 }, (_, i) => (
              <Skeleton key={i} className="h-11 w-full" />
            ))}
          </div>
        )
      ) : (
        <div className="grid gap-4 lg:grid-cols-2 lg:items-start">
          {SECTIONS.map((section) => {
            const items = rows.filter((row) => row.kind === section.kind);
            return (
              <section key={section.kind} className="space-y-1">
                <h2 className="text-sm font-medium">
                  {section.title} ({items.length})
                </h2>
                {items.length === 0 ? (
                  <p className="rounded-lg border border-dashed px-3 py-3 text-sm text-muted-foreground">
                    {section.empty}
                  </p>
                ) : (
                  <ul className="divide-y overflow-hidden rounded-lg border bg-card">
                    {items.map((row) => (
                      <li key={row.id}>
                        <button
                          type="button"
                          onClick={() => setDialog({ mode: "edit", row })}
                          className="flex min-h-11 w-full items-center gap-2 px-3 py-2 text-left text-sm outline-none transition-colors hover:bg-muted/50 focus-visible:bg-muted/50 active:bg-muted"
                        >
                          <span className="flex min-w-0 flex-1 flex-col gap-x-3 md:flex-row md:items-center">
                            <span className="flex min-w-0 items-center gap-2">
                              <span className="truncate font-medium">{row.name}</span>
                              {row.builtin && (
                                <Badge
                                  variant="secondary"
                                  title="Se asigna sola con el diccionario de comercios"
                                >
                                  Auto
                                </Badge>
                              )}
                              {!isPersonal && row.account_code && (
                                <span className="shrink-0 font-mono text-xs text-muted-foreground">
                                  {row.account_code}
                                </span>
                              )}
                            </span>
                            <span className="truncate text-xs text-muted-foreground md:ml-auto md:shrink-0">
                              {usageLabel(row.usage)}
                            </span>
                          </span>
                          <ChevronRightIcon
                            className="size-4 shrink-0 text-muted-foreground"
                            aria-hidden
                          />
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            );
          })}
        </div>
      )}

      <Dialog open={dialog !== null} onOpenChange={(open) => !open && setDialog(null)}>
        <DialogContent showCloseButton={false} className={MOBILE_DIALOG_CLASS}>
          {dialog?.mode === "delete" ? (
            <DeleteStep
              key={`delete-${dialog.row.id}`}
              row={dialog.row}
              rows={rows ?? []}
              isPersonal={isPersonal}
              onCancel={() => setDialog(null)}
              onDone={mutated}
              onStale={mutated}
            />
          ) : dialog ? (
            <EditStep
              key={dialog.mode === "edit" ? `edit-${dialog.row.id}` : "create"}
              row={dialog.mode === "edit" ? dialog.row : null}
              rows={rows ?? []}
              isPersonal={isPersonal}
              onCancel={() => setDialog(null)}
              onDelete={(row) => setDialog({ mode: "delete", row })}
              onDone={mutated}
              onStale={mutated}
            />
          ) : null}
        </DialogContent>
      </Dialog>
    </div>
  );
}

function EditStep({
  row, rows, isPersonal, onCancel, onDelete, onDone, onStale,
}: {
  // null = create mode
  row: CategoryRow | null;
  rows: CategoryRow[];
  isPersonal: boolean;
  onCancel: () => void;
  onDelete: (row: CategoryRow) => void;
  onDone: () => void;
  onStale: () => void;
}) {
  const [name, setName] = useState(row?.name ?? "");
  const [kind, setKind] = useState<CategoryKind>(row?.kind ?? "expense");
  const [accountCode, setAccountCode] = useState(row?.account_code ?? "");
  const [saving, setSaving] = useState(false);

  const key = categoryNameKey(name);
  // Same rule as the server: only a *changed* key is checked, so a legacy
  // duplicate stays editable and a case/accent variant of itself is allowed.
  const keyChanged = !row || key !== categoryNameKey(row.name);
  const duplicate =
    key && keyChanged
      ? rows.find((other) => other.id !== row?.id && categoryNameKey(other.name) === key)
      : undefined;

  // The server refuses a kind change while documents of the old kind use it.
  const blockedKind: CategoryKind | null = !row
    ? null
    : row.kind === "expense" && row.usage.expenses > 0
      ? "income"
      : row.kind === "income" && row.usage.services > 0
        ? "expense"
        : null;
  const blockers = blockedKind === "income" ? row?.usage.expenses : row?.usage.services;
  const blockerNoun =
    blockedKind === "income"
      ? blockers === 1 ? "gasto" : "gastos"
      : blockers === 1 ? "servicio" : "servicios";
  const kindHint = blockedKind
    ? `No se puede cambiar el tipo: la ${blockers === 1 ? "usa" : "usan"} ${blockers} ${blockerNoun}`
    : null;

  // Any change beyond case breaks the dictionary match (it is accent-sensitive).
  const dictionaryWarning =
    row?.builtin === true && name.trim().toLowerCase() !== row.name.toLowerCase();

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    event.stopPropagation();
    if (!key || duplicate || saving) return;
    setSaving(true);
    try {
      if (row) {
        // PUT is a full replace: always send the row's own account code and
        // parent, since personal organizations never see those fields.
        await put(`/catalog/categories/${row.id}`, {
          name: name.trim(),
          kind,
          account_code: isPersonal ? row.account_code : accountCode.trim() || null,
          parent_id: row.parent_id,
        });
        toast.success("Categoría guardada");
      } else {
        const created = await post<{ name: string }>("/catalog/categories", {
          name: name.trim(),
          kind,
          account_code: isPersonal ? null : accountCode.trim() || null,
        });
        toast.success(`Categoría «${created.name}» creada`);
      }
      onDone();
    } catch (err) {
      if (row && err instanceof ApiError && err.status === 404) {
        toast.error("Esa categoría ya no existe");
        onStale();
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
        <DialogTitle>{row ? "Editar categoría" : "Nueva categoría"}</DialogTitle>
        <DialogDescription className={row ? undefined : "sr-only"}>
          {row ? usageLabel(row.usage) : "Crea una categoría para clasificar tus movimientos."}
        </DialogDescription>
      </DialogHeader>
      <div className="space-y-3">
        <div className="space-y-1">
          <Label htmlFor="category-edit-name">Nombre</Label>
          <Input
            id="category-edit-name"
            // Typing is the point of "new"; on edit, do not pop the phone
            // keyboard over a dialog the user may only want to delete from.
            autoFocus={!row}
            maxLength={100}
            enterKeyHint="done"
            autoComplete="off"
            className={cn("text-base md:text-sm", TOUCH_CLASS)}
            value={name}
            aria-invalid={Boolean(duplicate) || undefined}
            onChange={(e) => setName(e.target.value)}
          />
          {duplicate && (
            <p className="text-sm text-destructive" role="status">
              Ya existe «{duplicate.name}».
            </p>
          )}
          {dictionaryWarning && (
            <p
              className="rounded-md border border-amber-300 bg-amber-50 px-2.5 py-2 text-xs text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-200"
              role="status"
            >
              Esta categoría se asigna sola con el diccionario de comercios. Si le cambias
              el nombre dejará de asignarse automáticamente; tus movimientos y reglas se
              conservan.
            </p>
          )}
        </div>
        <div className="space-y-1">
          <Label>Tipo</Label>
          <KindToggle value={kind} onChange={setKind} disabledKind={blockedKind} />
          {kindHint && <p className="text-xs text-muted-foreground">{kindHint}</p>}
        </div>
        {!isPersonal && (
          <div className="space-y-1">
            <Label htmlFor="category-edit-account">Cuenta contable</Label>
            <Input
              id="category-edit-account"
              inputMode="numeric"
              autoComplete="off"
              maxLength={20}
              className={cn("font-mono text-base md:text-sm", TOUCH_CLASS)}
              value={accountCode}
              onChange={(e) => setAccountCode(e.target.value)}
            />
          </div>
        )}
      </div>
      <DialogFooter>
        {row && (
          <Button
            type="button"
            variant="ghost"
            className={cn("text-destructive hover:text-destructive sm:mr-auto", TOUCH_CLASS)}
            onClick={() => onDelete(row)}
          >
            Eliminar…
          </Button>
        )}
        <Button type="button" variant="outline" className={TOUCH_CLASS} onClick={onCancel}>
          Cancelar
        </Button>
        <Button
          type="submit"
          className={TOUCH_CLASS}
          disabled={!key || Boolean(duplicate) || saving}
        >
          {saving ? "Guardando…" : row ? "Guardar" : "Crear categoría"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function DeleteStep({
  row, rows, isPersonal, onCancel, onDone, onStale,
}: {
  row: CategoryRow;
  rows: CategoryRow[];
  isPersonal: boolean;
  onCancel: () => void;
  onDone: () => void;
  onStale: () => void;
}) {
  const [targetId, setTargetId] = useState("");
  const [busy, setBusy] = useState(false);

  const used = row.usage.total > 0;
  // The server only merges within the same kind.
  const targets = rows.filter((other) => other.kind === row.kind && other.id !== row.id);
  const target = targets.find((other) => other.id === targetId);
  const kindWord = row.kind === "expense" ? "gasto" : "ingreso";
  const accountsDiffer =
    !isPersonal && target !== undefined &&
    (target.account_code ?? "") !== (row.account_code ?? "");

  async function remove() {
    if (busy || (used && !target)) return;
    setBusy(true);
    try {
      const query = used && target ? `?merge_into=${target.id}` : "";
      const res = await api<DeleteResult>(`/catalog/categories/${row.id}${query}`, {
        method: "DELETE",
      });
      if (used && target) {
        const moved = res?.moved?.transactions ?? 0;
        toast.success(
          `«${row.name}» fusionada con «${target.name}»` +
            (moved > 0
              ? ` · ${moved} ${moved === 1 ? "movimiento movido" : "movimientos movidos"}`
              : ""),
        );
      } else {
        toast.success(`Categoría «${row.name}» eliminada`);
      }
      onDone();
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        toast.error("Esa categoría ya no existe");
        onStale();
      } else if (err instanceof ApiError && err.status === 409) {
        // The usage changed underneath: show why and start over from fresh data.
        toast.error(err.message);
        onStale();
      } else {
        toast.error(err instanceof ApiError ? err.message : "Error");
      }
    } finally {
      setBusy(false);
    }
  }

  if (!used) {
    return (
      <>
        <DialogHeader>
          <DialogTitle>¿Eliminar «{row.name}»?</DialogTitle>
          <DialogDescription>
            No está en uso. Esta acción no se puede deshacer.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" className={TOUCH_CLASS} onClick={onCancel}>
            Cancelar
          </Button>
          <Button variant="destructive" className={TOUCH_CLASS} onClick={remove} disabled={busy}>
            {busy ? "Eliminando…" : "Eliminar"}
          </Button>
        </DialogFooter>
      </>
    );
  }

  if (targets.length === 0) {
    return (
      <>
        <DialogHeader>
          <DialogTitle>Eliminar «{row.name}»</DialogTitle>
          <DialogDescription>
            Se usa en {usageLabel(row.usage)}. No hay otra categoría de {kindWord} a la
            que mover sus movimientos. Crea una primero o cámbiale el nombre.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" className={TOUCH_CLASS} onClick={onCancel}>
            Cerrar
          </Button>
        </DialogFooter>
      </>
    );
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>Eliminar «{row.name}»</DialogTitle>
        <DialogDescription>
          Se usa en {usageLabel(row.usage)}. Para eliminarla, mueve todo a otra categoría:
        </DialogDescription>
      </DialogHeader>
      <div className="space-y-1">
        <Label>Mover a</Label>
        <Select value={targetId} onValueChange={setTargetId}>
          <SelectTrigger className="w-full max-md:data-[size=default]:h-11" aria-label="Mover a">
            <SelectValue placeholder="Elige una categoría" />
          </SelectTrigger>
          <SelectContent>
            {targets.map((other) => (
              <SelectItem key={other.id} value={other.id} className="max-md:min-h-11">
                {other.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {accountsDiffer && (
          <p className="text-xs text-muted-foreground">
            Los asientos ya contabilizados no cambian.
          </p>
        )}
      </div>
      <DialogFooter>
        <Button variant="outline" className={TOUCH_CLASS} onClick={onCancel}>
          Cancelar
        </Button>
        <Button
          variant="destructive"
          className={TOUCH_CLASS}
          onClick={remove}
          disabled={!target || busy}
        >
          {busy ? "Moviendo…" : "Mover y eliminar"}
        </Button>
      </DialogFooter>
    </>
  );
}
