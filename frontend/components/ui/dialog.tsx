"use client"

import * as React from "react"
import { Dialog as DialogPrimitive } from "radix-ui"

import { cn } from "@/lib/utils"
import { Button } from "@/components/ui/button"
import { XIcon } from "lucide-react"

function Dialog({
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Root>) {
  return <DialogPrimitive.Root data-slot="dialog" {...props} />
}

function DialogTrigger({
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Trigger>) {
  return <DialogPrimitive.Trigger data-slot="dialog-trigger" {...props} />
}

function DialogPortal({
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Portal>) {
  return <DialogPrimitive.Portal data-slot="dialog-portal" {...props} />
}

function DialogClose({
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Close>) {
  return <DialogPrimitive.Close data-slot="dialog-close" {...props} />
}

function DialogOverlay({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Overlay>) {
  return (
    <DialogPrimitive.Overlay
      data-slot="dialog-overlay"
      className={cn(
        "fixed inset-0 isolate z-50 bg-black/10 duration-100 supports-backdrop-filter:backdrop-blur-xs data-open:animate-in data-open:fade-in-0 data-closed:animate-out data-closed:fade-out-0",
        className
      )}
      {...props}
    />
  )
}

function DialogContent({
  className,
  children,
  showCloseButton = true,
  onPointerDownOutside,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Content> & {
  showCloseButton?: boolean
}) {
  const dialogId = React.useId()
  return (
    <DialogPortal>
      <DialogOverlay data-dialog={dialogId} />
      <DialogPrimitive.Content
        data-slot="dialog-content"
        onPointerDownOutside={(event) => {
          onPointerDownOutside?.(event)
          // A dialog stacked on top of this one (the PDF preview over an
          // editor). With a finger Radix reports the "outside" press only on
          // the click, when the upper dialog has just closed, and this one
          // would close along with it and lose what was typed. A press that
          // landed in another dialog, or on something already gone, is not a
          // press on this dialog's backdrop.
          const target = event.detail.originalEvent.target
          if (!(target instanceof Element)) return
          const overlay = target.closest("[data-slot=dialog-overlay]")
          if (
            !target.isConnected ||
            target.closest("[data-slot=dialog-content]") ||
            (overlay && overlay.getAttribute("data-dialog") !== dialogId)
          ) {
            event.preventDefault()
          }
        }}
        className={cn(
          // Never taller than the screen: the content scrolls inside the
          // dialog. A flex column (not a grid) so the close button can live in
          // a zero-height sticky row; children keep their height unless they
          // opt into shrinking themselves (flex-1 / shrink), hence :where().
          "fixed top-1/2 left-1/2 z-50 flex max-h-[calc(100dvh-2rem-env(safe-area-inset-top)-env(safe-area-inset-bottom))] w-full max-w-[calc(100%-2rem)] -translate-x-1/2 -translate-y-1/2 flex-col gap-4 overflow-y-auto overscroll-contain rounded-xl bg-popover p-4 text-sm text-popover-foreground ring-1 ring-foreground/10 duration-100 outline-none sm:max-w-sm [:where(&>*)]:shrink-0",
          // Phones: anchored to the top instead of centred, so the on-screen
          // keyboard does not cover the focused field and the footer.
          "max-md:top-[calc(env(safe-area-inset-top)+0.5rem)] max-md:translate-y-0",
          "data-open:animate-in data-open:fade-in-0 data-open:zoom-in-95 data-closed:animate-out data-closed:fade-out-0 data-closed:zoom-out-95",
          className
        )}
        {...props}
      >
        {children}
        {showCloseButton && (
          // Zero-height sticky row: the button stays in the corner while the
          // content scrolls under it. Last in the DOM (so the first field
          // still gets the initial focus), first visually; -mb-4 cancels the
          // gap this row would otherwise add. Sticky offsets count from the
          // content box, so top-0 is exactly where the row already sits.
          <div
            data-slot="dialog-close-anchor"
            className="pointer-events-none sticky top-0 z-20 order-first -mb-4 h-0"
          >
            <DialogPrimitive.Close data-slot="dialog-close" asChild>
              <Button
                variant="ghost"
                className="pointer-events-auto absolute -top-2 -right-2 max-md:bg-popover"
                size="icon-sm"
              >
                <XIcon
                />
                <span className="sr-only">Cerrar</span>
              </Button>
            </DialogPrimitive.Close>
          </div>
        )}
      </DialogPrimitive.Content>
    </DialogPortal>
  )
}

function DialogHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="dialog-header"
      className={cn("flex flex-col gap-2", className)}
      {...props}
    />
  )
}

function DialogFooter({
  className,
  showCloseButton = false,
  children,
  ...props
}: React.ComponentProps<"div"> & {
  showCloseButton?: boolean
}) {
  return (
    <div
      data-slot="dialog-footer"
      className={cn(
        // Sticks to the bottom edge when the dialog scrolls (-bottom-4: sticky
        // offsets count from the content box, the footer bleeds into the
        // padding). The background is the old bg-muted/50 flattened over the
        // popover colour: same pixels, but opaque, so nothing shows through.
        "sticky -bottom-4 z-10 -mx-4 -mb-4 flex flex-col-reverse gap-2 rounded-b-xl border-t bg-[color-mix(in_srgb,var(--muted)_50%,var(--popover))] p-4 sm:flex-row sm:justify-end",
        className
      )}
      {...props}
    >
      {children}
      {showCloseButton && (
        <DialogPrimitive.Close asChild>
          <Button variant="outline">Cerrar</Button>
        </DialogPrimitive.Close>
      )}
    </div>
  )
}

function DialogTitle({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Title>) {
  return (
    <DialogPrimitive.Title
      data-slot="dialog-title"
      className={cn(
        "font-heading text-base leading-none font-medium",
        className
      )}
      {...props}
    />
  )
}

function DialogDescription({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Description>) {
  return (
    <DialogPrimitive.Description
      data-slot="dialog-description"
      className={cn(
        "text-sm text-muted-foreground *:[a]:underline *:[a]:underline-offset-3 *:[a]:hover:text-foreground",
        className
      )}
      {...props}
    />
  )
}

export {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogOverlay,
  DialogPortal,
  DialogTitle,
  DialogTrigger,
}
