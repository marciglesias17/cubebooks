"use client";

// Generic dense data table with loading skeletons, empty state and an
// optional footer strip (e.g. totals) under the rows.
//
// Responsive: at md+ it renders the classic <table>; below md each row
// becomes a stacked card with "label / value" pairs so lists stay usable
// on phones. The card heading carries the title column on the left and the
// action columns (empty label) on the right; pairs whose value is empty are
// left out. The table footer becomes a summary block under the cards. A page
// can replace the card body altogether with `mobileCard`.
//
// Row navigation: `rowHref` makes rows behave like links (modifier-aware
// clicks on desktop, a real <Link> on mobile cards) and wins over
// `onRowClick` when both are provided.
//
// Narrow desktops: a column can declare `showFrom` to appear only from that
// breakpoint up. Below it the column is dropped from the table and its value
// moves into an info tooltip next to the row's main cell, so the table fits the
// screen instead of scrolling sideways. Everything is plain CSS breakpoints:
// no measuring, and the tooltip only ever lists the columns hidden right now.

import { isValidElement, type ReactNode } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Info } from "lucide-react";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { NO_HOVER, useMediaQuery } from "@/hooks/use-media-query";
import { navigate } from "@/lib/nav";
import { cn } from "@/lib/utils";

/** Breakpoints a column can wait for (md is where the table itself starts). */
export type ColumnBreakpoint = "lg" | "xl" | "2xl";

/** Where a cell is being rendered. */
export type CellContext = {
  /** True inside a mobile card, false in the desktop table and its tooltip. */
  mobile: boolean;
};

export type Column<T> = {
  key: string;
  label: string;
  className?: string;
  /**
   * Cell content. The second argument tells the two layouts apart: a card
   * that is itself a link (`rowHref`) cannot hold another link, so cells that
   * link somewhere else render plain text when `mobile` is true.
   */
  render?: (row: T, context: CellContext) => ReactNode;
  /**
   * Optional hint for the mobile card layout (ignored at md+):
   * "hide" omits the column, "title" renders its value as the card heading.
   * When no column is marked "title", the first labelled column is used.
   */
  mobile?: "hide" | "title";
  /**
   * Desktop only: this cell carries the info icon that lists the columns
   * hidden by `showFrom`. Without it the `mobile: "title"` column is used,
   * then the first labelled one; set it when the phone card and the desktop
   * row are identified by different columns.
   */
  anchor?: boolean;
  /**
   * Narrowest breakpoint at which the desktop table shows this column. Below
   * it the column is hidden and its value is listed in the row's info tooltip
   * instead. Leave it unset for the columns that must always be visible (the
   * row's identity, the amount, the status, the actions). Mobile cards ignore
   * it and keep showing every column.
   */
  showFrom?: ColumnBreakpoint;
  /**
   * What the info tooltip shows for this column while it is hidden. Defaults
   * to the cell content; set it when the cell is interactive or too wide to
   * read inside a tooltip.
   */
  tooltip?: (row: T) => ReactNode;
};

// Literal class names (not interpolated) so Tailwind's scanner emits them.
const CELL_FROM: Record<ColumnBreakpoint, string> = {
  lg: "hidden lg:table-cell",
  xl: "hidden xl:table-cell",
  "2xl": "hidden 2xl:table-cell",
};
// A tooltip line is the mirror image: visible only while its column is hidden.
const TIP_UNTIL: Record<ColumnBreakpoint, string> = {
  lg: "lg:hidden",
  xl: "xl:hidden",
  "2xl": "2xl:hidden",
};
const ORDER: ColumnBreakpoint[] = ["lg", "xl", "2xl"];

/** Info icon whose tooltip lists the row's currently hidden columns. */
function HiddenColumnsTip<T>({ columns, row }: { columns: Column<T>[]; row: T }) {
  // A tooltip opens on hover or keyboard focus only; a tap does nothing. On
  // touch screens (a phone held sideways, a tablet) it is a popover instead.
  const touch = useMediaQuery(NO_HOVER);
  // The icon itself disappears once the widest-waiting column is on screen.
  const last = ORDER.filter((bp) => columns.some((col) => col.showFrom === bp)).pop();
  if (!last) return null;

  const trigger = (
    <button
      type="button"
      aria-label="Más información"
      className={cn(
        "inline-flex shrink-0 rounded-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        // The icon is 14px: the pseudo-element gives the finger a wider target.
        touch && "relative after:absolute after:-inset-3",
        TIP_UNTIL[last],
      )}
      // A row can be a link or a click target: the icon must not trigger it.
      onClick={(e) => e.stopPropagation()}
    >
      <Info className="size-3.5" />
    </button>
  );
  const list = (
    <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
      {columns.map((col) => (
        <div key={col.key} className={cn("contents", TIP_UNTIL[col.showFrom!])}>
          <dt className="opacity-70">{col.label}</dt>
          {/* Cell content reused as-is: let clipped long text wrap in full
              and keep muted text readable on the dark tooltip. */}
          <dd className="min-w-0 break-words [&_.text-muted-foreground]:text-inherit [&_[data-long-text]]:max-w-none [&_[data-long-text]]:whitespace-normal">
            {col.tooltip ? col.tooltip(row) : cellContent(col, row, DESKTOP)}
          </dd>
        </div>
      ))}
    </dl>
  );

  if (touch) {
    return (
      <Popover>
        <PopoverTrigger asChild>{trigger}</PopoverTrigger>
        {/* Same dark look as the tooltip it stands in for. */}
        <PopoverContent
          side="bottom"
          align="start"
          collisionPadding={12}
          className="w-auto max-w-[min(24rem,calc(100vw-1.5rem))] rounded-md bg-foreground px-3 py-2 text-xs text-background ring-0"
          // Taps inside the list must not reach the row underneath.
          onClick={(e) => e.stopPropagation()}
        >
          {list}
        </PopoverContent>
      </Popover>
    );
  }
  return (
    <Tooltip>
      <TooltipTrigger asChild>{trigger}</TooltipTrigger>
      <TooltipContent side="right" className="max-w-sm">
        {list}
      </TooltipContent>
    </Tooltip>
  );
}

type DataTableProps<T> = {
  columns: Column<T>[];
  rows: T[];
  loading?: boolean;
  onRowClick?: (row: T) => void;
  /**
   * Optional per-row destination. When it returns a href, the row navigates
   * like a real link: modifier/middle clicks open a new tab and the mobile
   * card becomes an actual <Link>. Takes precedence over `onRowClick`; rows
   * where it returns undefined fall back to `onRowClick`.
   */
  rowHref?: (row: T) => string | undefined;
  footer?: ReactNode;
  emptyText?: string;
  /**
   * Custom body for the mobile card, for lists where "label / value" pairs
   * waste the screen (bank movements). It replaces the title and the pairs;
   * the card container, the row link and the action columns stay.
   */
  mobileCard?: (row: T) => ReactNode;
};

const SKELETON_ROWS = 6;

/** Resolve a cell's content: custom renderer, raw field value, or a dash. */
function cellContent<T>(col: Column<T>, row: T, context: CellContext): ReactNode {
  return col.render
    ? col.render(row, context)
    : (((row as Record<string, unknown>)[col.key] as ReactNode) ?? "—");
}

const DESKTOP: CellContext = { mobile: false };
const MOBILE: CellContext = { mobile: true };

/**
 * Whether a cell has nothing to say: no value, or the dash pages print for
 * one (bare or wrapped in elements, e.g. a muted <span>). Mobile cards
 * skip those pairs instead of spending a line on "Label —".
 */
function isEmptyCell(content: ReactNode): boolean {
  if (content === null || content === undefined || typeof content === "boolean") return true;
  if (typeof content === "string") return content.trim() === "" || content.trim() === "—";
  if (Array.isArray(content)) return content.every(isEmptyCell);
  if (isValidElement<{ children?: ReactNode }>(content)) {
    // An element without children draws itself (an icon, <Money />): not empty.
    // With children it is as empty as they are, e.g. `{icon && <Icon />}—`.
    const children = content.props.children;
    return children !== undefined && isEmptyCell(children);
  }
  return false;
}

// Inside a card that is one big link, the controls a cell may hold (menus,
// switches, pickers) are lifted above the link's stretched hit area.
const ABOVE_CARD_LINK =
  "[&_:is(a,button,input,select,textarea,[role=switch],[role=combobox],[role=checkbox])]:relative [&_:is(a,button,input,select,textarea,[role=switch],[role=combobox],[role=checkbox])]:z-10";

export function DataTable<T>({
  columns,
  rows,
  loading = false,
  onRowClick,
  rowHref,
  footer,
  emptyText = "Sin resultados",
  mobileCard,
}: DataTableProps<T>) {
  const router = useRouter();
  // Partition columns for the mobile card layout. Columns with an empty
  // label are action cells (menus/buttons) and land in the card footer.
  const mobileColumns = columns.filter((col) => col.mobile !== "hide");
  const titleColumn =
    mobileColumns.find((col) => col.mobile === "title") ??
    mobileColumns.find((col) => col.label !== "");
  const actionColumns = mobileColumns.filter((col) => col.label === "");
  const detailColumns = mobileColumns.filter(
    (col) => col !== titleColumn && col.label !== "",
  );
  // Desktop: columns that step aside on narrow screens, and the always-visible
  // cell that carries the info tooltip listing them.
  const collapsible = columns.filter((col) => col.showFrom);
  const anchorColumn =
    columns.find((col) => col.anchor && !col.showFrom) ??
    columns.find((col) => col.mobile === "title" && !col.showFrom) ??
    columns.find((col) => col.label !== "" && !col.showFrom);

  function desktopCell(col: Column<T>, row: T): ReactNode {
    if (col !== anchorColumn || collapsible.length === 0) return cellContent(col, row, DESKTOP);
    return (
      <div className="flex items-center gap-1.5">
        <div className="min-w-0">{cellContent(col, row, DESKTOP)}</div>
        <HiddenColumnsTip columns={collapsible} row={row} />
      </div>
    );
  }

  return (
    <>
      {/* Desktop table (md and up) */}
      <TooltipProvider delayDuration={150}>
      <div className="hidden overflow-hidden rounded-lg border bg-card md:block">
        <Table className="text-sm">
          <TableHeader>
            <TableRow className="bg-muted/50 hover:bg-muted/50">
              {columns.map((col) => (
                <TableHead
                  key={col.key}
                  className={cn(
                    "h-9 text-xs font-medium text-muted-foreground",
                    col.className,
                    col.showFrom && CELL_FROM[col.showFrom],
                  )}
                >
                  {col.label}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {loading &&
              Array.from({ length: SKELETON_ROWS }).map((_, i) => (
                <TableRow key={`skeleton-${i}`}>
                  {columns.map((col) => (
                    <TableCell
                      key={col.key}
                      className={cn("py-2", col.showFrom && CELL_FROM[col.showFrom])}
                    >
                      <Skeleton className="h-4 w-full max-w-32" />
                    </TableCell>
                  ))}
                </TableRow>
              ))}

            {!loading && rows.length === 0 && (
              <TableRow>
                <TableCell
                  colSpan={columns.length}
                  className="h-20 text-center whitespace-normal text-muted-foreground"
                >
                  {emptyText}
                </TableCell>
              </TableRow>
            )}

            {!loading &&
              rows.map((row, i) => {
                const rowKey = (row as { id?: string | number }).id ?? i;
                const href = rowHref?.(row);
                return (
                  <TableRow
                    key={rowKey}
                    onClick={
                      href
                        ? (e) => navigate(e, href, router)
                        : onRowClick
                          ? () => onRowClick(row)
                          : undefined
                    }
                    // Middle-click fires "auxclick", not "click".
                    onAuxClick={
                      href
                        ? (e) => {
                            if (e.button === 1) window.open(href, "_blank");
                          }
                        : undefined
                    }
                    className={cn((href || onRowClick) && "cursor-pointer")}
                  >
                    {columns.map((col) => (
                      <TableCell
                        key={col.key}
                        className={cn(
                          "py-2",
                          col.className,
                          col.showFrom && CELL_FROM[col.showFrom],
                        )}
                      >
                        {desktopCell(col, row)}
                      </TableCell>
                    ))}
                  </TableRow>
                );
              })}
          </TableBody>
        </Table>
        {footer && (
          <div className="border-t bg-muted/50 px-3 py-2 text-sm font-medium">{footer}</div>
        )}
      </div>
      </TooltipProvider>

      {/* Mobile cards (below md) */}
      <div className="space-y-2 md:hidden">
        {loading &&
          Array.from({ length: SKELETON_ROWS }).map((_, i) => (
            <div key={`skeleton-${i}`} className="space-y-2.5 rounded-lg border bg-card p-3">
              <Skeleton className="h-4 w-32" />
              <Skeleton className="h-3.5 w-full" />
              <Skeleton className="h-3.5 w-2/3" />
            </div>
          ))}

        {!loading && rows.length === 0 && (
          <div className="rounded-lg border bg-card px-4 py-10 text-center text-sm text-muted-foreground">
            {emptyText}
          </div>
        )}

        {!loading &&
          rows.map((row, i) => {
            const rowKey = (row as { id?: string | number }).id ?? i;
            const href = rowHref?.(row);

            const actions =
              actionColumns.length > 0
                ? actionColumns.map((col) => (
                    <span key={col.key}>{cellContent(col, row, MOBILE)}</span>
                  ))
                : null;

            if (mobileCard) {
              // Page-defined body: container, link and actions as always.
              const body = mobileCard(row);
              const footerActions = actions && (
                <div className="flex items-center justify-end gap-1 border-t px-3 py-2">
                  {actions}
                </div>
              );
              if (href) {
                // Real link so long-press/modifier gestures work natively.
                // Action buttons stay outside the link so they remain tappable.
                return (
                  <div key={rowKey} className="overflow-hidden rounded-lg border bg-card text-sm">
                    <Link href={href} className="block p-3 transition-colors active:bg-muted/50">
                      {body}
                    </Link>
                    {footerActions}
                  </div>
                );
              }
              return (
                <div
                  key={rowKey}
                  onClick={onRowClick ? () => onRowClick(row) : undefined}
                  className={cn(
                    "overflow-hidden rounded-lg border bg-card text-sm",
                    onRowClick && "cursor-pointer transition-colors active:bg-muted/50",
                  )}
                >
                  <div className="p-3">{body}</div>
                  {footerActions}
                </div>
              );
            }

            const title = titleColumn ? cellContent(titleColumn, row, MOBILE) : null;
            const details = detailColumns
              .map((col) => ({ col, content: cellContent(col, row, MOBILE) }))
              .filter((detail) => !isEmptyCell(detail.content));

            return (
              <div
                key={rowKey}
                onClick={!href && onRowClick ? () => onRowClick(row) : undefined}
                className={cn(
                  "relative rounded-lg border bg-card p-3 text-sm",
                  href && "transition-colors has-[[data-card-link]:active]:bg-muted/50",
                  !href && onRowClick && "cursor-pointer transition-colors active:bg-muted/50",
                )}
              >
                {/* Heading: title on the left, row actions on the right. */}
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0 flex-1 font-medium">
                    {href ? (
                      // Real link so long-press/modifier gestures work natively.
                      // Its ::after stretches over the whole card, so the card
                      // is one tap target without wrapping the actions in <a>.
                      <Link
                        href={href}
                        data-card-link=""
                        aria-label={titleColumn ? undefined : "Abrir"}
                        className="block after:absolute after:inset-0 after:rounded-lg"
                      >
                        {title}
                      </Link>
                    ) : (
                      title
                    )}
                  </div>
                  {actions && (
                    // -m-1: 28px buttons sit flush with the card padding.
                    <div className="relative z-10 -m-1 flex shrink-0 items-center gap-1">
                      {actions}
                    </div>
                  )}
                </div>

                {details.length > 0 && (
                  <div className={cn("mt-2 space-y-1", href && ABOVE_CARD_LINK)}>
                    {details.map(({ col, content }) => (
                      <div key={col.key} className="flex items-start justify-between gap-3">
                        <span className="shrink-0 text-xs leading-5 text-muted-foreground">
                          {col.label}
                        </span>
                        <span className="min-w-0 text-right break-words">{content}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })}

        {footer && (
          <div className="rounded-lg border bg-muted/50 px-3 py-2 text-sm font-medium">
            {footer}
          </div>
        )}
      </div>
    </>
  );
}
