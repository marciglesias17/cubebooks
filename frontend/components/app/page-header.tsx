"use client";

// Page header: title + optional description, back link, and actions (top-right).

import type { ReactNode } from "react";
import Link from "next/link";
import { ArrowLeft } from "lucide-react";

type PageHeaderProps = {
  title: string;
  description?: string;
  backHref?: string;
  actions?: ReactNode;
};

export function PageHeader({ title, description, backHref, actions }: PageHeaderProps) {
  return (
    // Below sm the title/description stack above the actions row.
    <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between sm:gap-4">
      <div className="flex items-start gap-2">
        {backHref && (
          <Link
            href={backHref}
            aria-label="Volver"
            // Below md the arrow is a 44px touch target; the negative margin
            // keeps it from pushing the title or growing the header row.
            // shrink-0: a long title must not squeeze it below that width.
            className="flex shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground max-md:-m-2 max-md:size-11 md:mt-1 md:p-1"
          >
            <ArrowLeft className="size-5 md:size-4" />
          </Link>
        )}
        <div>
          <h1 className="text-xl font-bold tracking-tight">{title}</h1>
          {description && (
            <p className="mt-0.5 text-sm text-muted-foreground">{description}</p>
          )}
        </div>
      </div>
      {actions && (
        // Below sm the actions wrap and stretch across the row so the
        // primary button keeps a full-width, app-like look.
        <div className="flex w-full flex-wrap items-center gap-2 max-sm:*:flex-1 sm:w-auto sm:shrink-0">
          {actions}
        </div>
      )}
    </div>
  );
}
