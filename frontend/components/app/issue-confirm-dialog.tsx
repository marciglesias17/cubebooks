"use client";

// Last check before issuing an invoice or a quote: issuing assigns the number
// and locks the document, so the customer and the total are shown first.

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Money } from "@/components/app/money";

type IssueConfirmDialogProps = {
  open: boolean;
  /** "¿Emitir la factura?" and the like. */
  title: string;
  contactName: string;
  total: number | string;
  currency: string;
  onConfirm: () => void;
  onClose: () => void;
};

export function IssueConfirmDialog({
  open,
  title,
  contactName,
  total,
  currency,
  onConfirm,
  onClose,
}: IssueConfirmDialogProps) {
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            Se le asignará número y fecha y ya no se podrá editar.
          </DialogDescription>
        </DialogHeader>
        <dl className="space-y-2 rounded-lg border bg-muted/30 p-3 text-sm">
          <div className="flex justify-between gap-3">
            <dt className="shrink-0 text-muted-foreground">Cliente</dt>
            <dd className="min-w-0 text-right font-medium break-words">{contactName}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="shrink-0 text-muted-foreground">Total</dt>
            <dd className="font-semibold">
              <Money value={total} currency={currency} />
            </dd>
          </div>
        </dl>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancelar
          </Button>
          <Button onClick={onConfirm}>Emitir</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
