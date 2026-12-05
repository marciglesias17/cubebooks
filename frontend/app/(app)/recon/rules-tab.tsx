"use client";

// Rules manager for the "Reglas" tab: list with activation toggles plus the
// creation dialog. Rules run by priority before the reconciliation engine.

import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { Plus } from "lucide-react";
import { api, post, put, ApiError } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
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
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";

type Category = { id: string; name: string; kind: string };

type RuleConditions = {
  description_regex?: string;
  sign?: string;
  amount_min?: number | string;
  amount_max?: number | string;
  bank_account_id?: string;
};
type RuleActions = {
  auto_exclude?: boolean;
  writeoff_kind?: string;
  set_category?: string;
  set_category_id?: string; // legacy field written by older rules
};
type Rule = {
  id: string;
  name: string;
  priority: number;
  conditions: RuleConditions;
  actions: RuleActions;
  is_active: boolean;
};

const WRITEOFF_LABEL: Record<string, string> = {
  bank_fee: "write-off comisión bancaria",
  fx_difference: "write-off diferencia de cambio",
  discount: "write-off descuento",
  rounding: "write-off redondeo",
};

/** Human-readable one-liner describing a rule's conditions and actions. */
function ruleSummary(rule: Rule, categoryNames: Map<string, string>): string {
  const parts: string[] = [];
  const c = rule.conditions ?? {};
  if (c.description_regex) parts.push(`descripción ~ /${c.description_regex}/`);
  if (c.sign === "credit") parts.push("solo entradas");
  if (c.sign === "debit") parts.push("solo salidas");
  if (c.amount_min != null) parts.push(`importe ≥ ${c.amount_min}`);
  if (c.amount_max != null) parts.push(`importe ≤ ${c.amount_max}`);
  const a = rule.actions ?? {};
  const actionParts: string[] = [];
  if (a.auto_exclude) actionParts.push("excluir");
  if (a.writeoff_kind) actionParts.push(WRITEOFF_LABEL[a.writeoff_kind] ?? a.writeoff_kind);
  const categoryId = a.set_category ?? a.set_category_id;
  if (categoryId) {
    const name = categoryNames.get(categoryId);
    actionParts.push(name ? `categoría ${name}` : "asignar categoría");
  }
  const action = actionParts.join(" · ") || "sin acción";
  return `${parts.join(" · ") || "cualquier movimiento"} → ${action}`;
}

export function RulesTab() {
  const [rules, setRules] = useState<Rule[] | null>(null);
  const [categories, setCategories] = useState<Category[]>([]);
  const [ruleDialogOpen, setRuleDialogOpen] = useState(false);

  const refreshRules = useCallback(() => {
    api<Rule[]>("/recon/rules").then(setRules).catch(console.error);
  }, []);

  useEffect(() => {
    // Both kinds: categorization rules also apply to incoming movements.
    Promise.all([
      api<Category[]>("/catalog/categories?kind=expense"),
      api<Category[]>("/catalog/categories?kind=income"),
    ])
      .then(([expense, income]) => setCategories([...expense, ...income]))
      .catch(console.error);
    refreshRules();
  }, [refreshRules]);

  const categoryNames = useMemo(
    () => new Map(categories.map((category) => [category.id, category.name])),
    [categories],
  );

  // The backend PUT expects the full rule payload, so send everything back
  // with the flipped flag.
  async function toggleRule(rule: Rule) {
    try {
      await put(`/recon/rules/${rule.id}`, {
        name: rule.name,
        priority: rule.priority,
        conditions: rule.conditions,
        actions: rule.actions,
        is_active: !rule.is_active,
      });
      refreshRules();
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error");
    }
  }

  return (
    <>
      <Card>
        <CardHeader className="flex flex-row items-center justify-between pb-2">
          <div>
            <CardTitle className="text-sm font-semibold">Reglas</CardTitle>
            <p className="mt-0.5 text-xs text-muted-foreground">
              Se aplican por prioridad antes del motor de conciliación
            </p>
          </div>
          <Button size="sm" variant="outline" onClick={() => setRuleDialogOpen(true)}>
            <Plus className="size-4" />
            Nueva regla
          </Button>
        </CardHeader>
        <CardContent>
          {rules === null && <Skeleton className="h-16 w-full" />}
          {rules !== null && rules.length === 0 && (
            <p className="py-4 text-center text-sm text-muted-foreground">
              Sin reglas. Crea una para excluir o clasificar movimientos automáticamente.
            </p>
          )}
          {rules !== null && rules.length > 0 && (
            <div className="divide-y">
              {rules.map((rule) => (
                <div key={rule.id} className="flex items-center justify-between gap-4 py-2.5">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="min-w-0 truncate text-sm font-medium">{rule.name}</span>
                      <Badge variant="outline" className="shrink-0 md:text-[10px]">
                        Prioridad {rule.priority}
                      </Badge>
                    </div>
                    <p className="mt-0.5 truncate text-xs text-muted-foreground">
                      {ruleSummary(rule, categoryNames)}
                    </p>
                  </div>
                  <Switch
                    checked={rule.is_active}
                    onCheckedChange={() => toggleRule(rule)}
                    aria-label={`Activar ${rule.name}`}
                  />
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {ruleDialogOpen && (
        <RuleDialog
          categories={categories}
          onClose={(created) => {
            setRuleDialogOpen(false);
            if (created) refreshRules();
          }}
        />
      )}
    </>
  );
}

// --- New rule dialog ---------------------------------------------------------

function RuleDialog({
  categories,
  onClose,
}: {
  categories: Category[];
  onClose: (created: boolean) => void;
}) {
  const [form, setForm] = useState({
    name: "",
    priority: "100",
    regex: "",
    amountMin: "",
    amountMax: "",
    sign: "any",
    exclude: false,
    writeoffKind: "bank_fee",
    categoryId: "none",
  });
  const [saving, setSaving] = useState(false);

  // A rule needs at least one action: exclude, write-off or category assignment.
  const hasAction =
    form.exclude || form.writeoffKind !== "none" || form.categoryId !== "none";

  async function create() {
    // Build the conditions/actions JSON exactly as the engine expects.
    const conditions: RuleConditions = {};
    if (form.regex.trim()) conditions.description_regex = form.regex.trim();
    if (form.sign !== "any") conditions.sign = form.sign;
    if (form.amountMin !== "") conditions.amount_min = Number(form.amountMin);
    if (form.amountMax !== "") conditions.amount_max = Number(form.amountMax);

    const actions: RuleActions = {};
    if (form.exclude) {
      actions.auto_exclude = true;
    } else {
      if (form.writeoffKind !== "none") actions.writeoff_kind = form.writeoffKind;
      if (form.categoryId !== "none") actions.set_category = form.categoryId;
    }

    setSaving(true);
    try {
      await post("/recon/rules", {
        name: form.name.trim(),
        priority: Number(form.priority) || 100,
        conditions,
        actions,
        is_active: true,
      });
      toast.success("Regla creada");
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
          <DialogTitle>Nueva regla</DialogTitle>
        </DialogHeader>
        <div className="space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div className="sm:col-span-2 space-y-1">
              <Label>Nombre *</Label>
              <Input
                value={form.name}
                placeholder="Comisiones del banco"
                onChange={(e) => setForm({ ...form, name: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label>Prioridad</Label>
              <Input
                type="number"
                value={form.priority}
                onChange={(e) => setForm({ ...form, priority: e.target.value })}
              />
            </div>
          </div>

          <div>
            <div className="mb-2 text-xs font-medium tracking-wider text-muted-foreground uppercase">
              Condiciones
            </div>
            <div className="space-y-3">
              <div className="space-y-1">
                <Label>Regex en descripción</Label>
                <Input
                  value={form.regex}
                  placeholder="COMISION|MANTENIMIENTO"
                  // A regex: the phone keyboard must not capitalize or "fix" it.
                  autoCapitalize="none"
                  autoCorrect="off"
                  spellCheck={false}
                  onChange={(e) => setForm({ ...form, regex: e.target.value })}
                />
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div className="space-y-1">
                  <Label>Importe mín.</Label>
                  <Input
                    type="number"
                    value={form.amountMin}
                    onChange={(e) => setForm({ ...form, amountMin: e.target.value })}
                  />
                </div>
                <div className="space-y-1">
                  <Label>Importe máx.</Label>
                  <Input
                    type="number"
                    value={form.amountMax}
                    onChange={(e) => setForm({ ...form, amountMax: e.target.value })}
                  />
                </div>
                <div className="space-y-1">
                  <Label>Signo</Label>
                  <Select value={form.sign} onValueChange={(v) => setForm({ ...form, sign: v })}>
                    <SelectTrigger className="w-full">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="any">Cualquiera</SelectItem>
                      <SelectItem value="credit">Entrada (abono)</SelectItem>
                      <SelectItem value="debit">Salida (cargo)</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
              </div>
            </div>
          </div>

          <div>
            <div className="mb-2 text-xs font-medium tracking-wider text-muted-foreground uppercase">
              Acciones
            </div>
            <div className="space-y-3">
              <div className="flex items-center justify-between rounded-md border px-3 py-2">
                <div>
                  <div className="text-sm font-medium">Excluir movimiento</div>
                  <div className="text-xs text-muted-foreground">
                    No se contabiliza ni se concilia
                  </div>
                </div>
                <Switch
                  checked={form.exclude}
                  onCheckedChange={(checked) => setForm({ ...form, exclude: checked })}
                  aria-label="Excluir movimiento"
                />
              </div>
              {!form.exclude && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div className="space-y-1">
                    <Label>Write-off</Label>
                    <Select
                      value={form.writeoffKind}
                      onValueChange={(v) => setForm({ ...form, writeoffKind: v })}
                    >
                      <SelectTrigger className="w-full">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="none">Sin write-off</SelectItem>
                        <SelectItem value="bank_fee">Comisión bancaria</SelectItem>
                        <SelectItem value="fx_difference">Diferencia de cambio</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="space-y-1">
                    <Label>Asignar categoría</Label>
                    <Select
                      value={form.categoryId}
                      onValueChange={(v) => setForm({ ...form, categoryId: v })}
                    >
                      <SelectTrigger className="w-full">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="none">Sin categoría</SelectItem>
                        {categories.map((category) => (
                          <SelectItem key={category.id} value={category.id}>
                            {category.name}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                </div>
              )}
            </div>
          </div>

          <Button
            className="w-full"
            onClick={create}
            disabled={!form.name.trim() || !hasAction || saving}
          >
            {saving ? "Creando…" : "Crear regla"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
