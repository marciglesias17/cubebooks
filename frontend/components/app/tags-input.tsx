"use client";

// Simple chips input: Enter adds a tag, X (or Backspace on empty) removes.

import { useState } from "react";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";

type TagsInputProps = {
  value: string[];
  onChange: (value: string[]) => void;
  placeholder?: string;
  className?: string;
};

export function TagsInput({
  value,
  onChange,
  placeholder = "Añadir etiqueta…",
  className,
}: TagsInputProps) {
  const [draft, setDraft] = useState("");

  function addDraft() {
    const tag = draft.trim();
    if (tag && !value.includes(tag)) onChange([...value, tag]);
    setDraft("");
  }

  return (
    <div
      className={cn(
        "flex min-h-9 flex-wrap items-center gap-1 rounded-md border border-input bg-transparent px-2 py-1 text-sm focus-within:border-ring focus-within:ring-[3px] focus-within:ring-ring/50",
        className,
      )}
    >
      {value.map((tag) => (
        <span
          key={tag}
          className="inline-flex items-center gap-1 rounded-md bg-muted px-2 py-0.5 text-xs"
        >
          {tag}
          <button
            type="button"
            aria-label={`Quitar ${tag}`}
            // Touch screens: a wider invisible hit area around the 12px icon.
            className="relative text-muted-foreground hover:text-foreground [@media(pointer:coarse)]:after:absolute [@media(pointer:coarse)]:after:-inset-2"
            onClick={() => onChange(value.filter((t) => t !== tag))}
          >
            <X className="size-3" />
          </button>
        </span>
      ))}
      <input
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            addDraft();
          } else if (e.key === "Backspace" && draft === "" && value.length > 0) {
            onChange(value.slice(0, -1));
          }
        }}
        onBlur={addDraft}
        placeholder={value.length === 0 ? placeholder : undefined}
        // 16px on phones: iOS zooms the page when a smaller input is focused.
        className="min-w-24 flex-1 bg-transparent text-base outline-none placeholder:text-muted-foreground md:text-sm"
      />
    </div>
  );
}
