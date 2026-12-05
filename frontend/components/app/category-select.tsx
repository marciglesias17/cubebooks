"use client";

import { useState } from "react";
import { cn } from "@/lib/utils";
import type { CategoryKind, CategoryLite } from "@/lib/categories";
import {
  Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectSeparator,
  SelectTrigger, SelectValue,
} from "@/components/ui/select";
import { CategoryCreateDialog } from "@/components/app/category-dialog";

// Radix Select items reject empty-string values, so both are sentinels.
const NONE = "__none__";
const NEW = "__new__";

const ITEM_CLASS = "max-md:min-h-11";
// The kit sets the trigger height through a `data-[size=…]` variant, which
// outranks a plain `h-11`; the same variant is needed to reach 44px on phones.
const TRIGGER_TOUCH_CLASS = "max-md:data-[size=default]:h-11";

const GROUP_LABEL: Record<CategoryKind, string> = {
  expense: "Gastos",
  income: "Ingresos",
};

/**
 * Category picker with a last option that creates a category on the spot, so
 * nobody has to leave the screen they are categorizing in.
 */
export function CategorySelect({
  categories, value, onChange, onCreated, onRefreshed, defaultKind = "expense", placeholder,
  allowNone = true, triggerClassName,
}: {
  categories: CategoryLite[];
  // null = no category
  value: string | null;
  // `created` carries the new category: the parent's list is still stale in
  // the tick it is called.
  onChange: (id: string | null, created?: CategoryLite) => void;
  // The parent appends it to its own list.
  onCreated: (category: CategoryLite) => void;
  // The create dialog found the list stale and fetched it again: the parent
  // replaces its own with it.
  onRefreshed?: (categories: CategoryLite[]) => void;
  // Kind preselected in the create dialog; its group is listed first.
  defaultKind?: CategoryKind;
  // Shown while the categories load (or when the value is not in the list).
  placeholder?: string;
  allowNone?: boolean;
  triggerClassName?: string;
}) {
  const [creating, setCreating] = useState(false);

  const kinds: CategoryKind[] =
    defaultKind === "income" ? ["income", "expense"] : ["expense", "income"];
  const current = value === null ? undefined : categories.find((c) => c.id === value);
  // A value without a matching item would render an empty trigger; "" makes
  // Radix show the placeholder instead (e.g. the row's own name while loading).
  const selectValue = value === null ? (allowNone ? NONE : "") : current ? value : "";

  function handleValue(next: string) {
    if (next === NEW) {
      // Never forwarded: the Select is controlled, so it keeps showing the
      // current value. Open the dialog once the Select has closed and released
      // its focus and pointer-events locks.
      setTimeout(() => setCreating(true), 0);
      return;
    }
    // Radix emits "" when it resets to the placeholder; nothing was chosen.
    if (next === "") return;
    onChange(next === NONE ? null : next);
  }

  return (
    <>
      <Select value={selectValue} onValueChange={handleValue}>
        <SelectTrigger
          className={cn(TRIGGER_TOUCH_CLASS, triggerClassName)}
          title={current?.name ?? placeholder}
        >
          <SelectValue placeholder={placeholder ?? "Sin categoría"} />
        </SelectTrigger>
        <SelectContent>
          {allowNone && (
            <SelectItem value={NONE} className={ITEM_CLASS}>Sin categoría</SelectItem>
          )}
          {kinds.map((kind) => {
            const rows = categories.filter((c) => c.kind === kind);
            if (rows.length === 0) return null;
            return (
              <SelectGroup key={kind} className="p-0">
                <SelectLabel>{GROUP_LABEL[kind]}</SelectLabel>
                {rows.map((category) => (
                  <SelectItem key={category.id} value={category.id} className={ITEM_CLASS}>
                    {category.name}
                  </SelectItem>
                ))}
              </SelectGroup>
            );
          })}
          <SelectSeparator className="mx-0" />
          <SelectItem value={NEW} className={cn(ITEM_CLASS, "font-medium")}>
            ＋ Nueva categoría…
          </SelectItem>
        </SelectContent>
      </Select>
      <CategoryCreateDialog
        open={creating}
        onOpenChange={setCreating}
        categories={categories}
        defaultKind={defaultKind}
        onRefreshed={onRefreshed}
        onCreated={(category) => {
          onCreated(category);
          onChange(category.id, category);
        }}
        onUseExisting={(category) => onChange(category.id, category)}
      />
    </>
  );
}
