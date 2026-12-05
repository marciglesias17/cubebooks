"use client"

import * as React from "react"

import { Input } from "@/components/ui/input"
import { normalizeAmount } from "@/lib/amount"

/** Canonical amount shown the Spanish way (decimal comma). */
function toDisplay(value: string): string {
  return value.replace(".", ",")
}

type AmountInputProps = Omit<
  React.ComponentProps<typeof Input>,
  "value" | "onChange" | "type" | "inputMode"
> & {
  /** Canonical value: digits with an optional "." decimal part, or "". */
  value: string
  /** Receives the canonical value, never the raw text. */
  onValueChange: (value: string) => void
  allowNegative?: boolean
}

/**
 * Text input for amounts, quantities and percentages. Unlike type="number" it
 * opens the decimal keypad on phones, accepts a comma, and selects its content
 * on focus so a placeholder "0" is replaced by the first key press. The parent
 * keeps holding a canonical dot-decimal string.
 */
function AmountInput({
  value,
  onValueChange,
  allowNegative = false,
  onFocus,
  onBlur,
  ...props
}: AmountInputProps) {
  const [text, setText] = React.useState(() => toDisplay(value))
  const [seen, setSeen] = React.useState(value)

  // The value changed from outside (load, reset, sibling input bound to the
  // same field): show it, unless it is just what the current text stands for.
  if (value !== seen) {
    setSeen(value)
    if (normalizeAmount(text) !== value) setText(toDisplay(value))
  }

  return (
    <Input
      {...props}
      type="text"
      inputMode="decimal"
      autoComplete="off"
      value={text}
      onChange={(e) => {
        let next = e.target.value.replace(allowNegative ? /[^\d.,-]/g : /[^\d.,]/g, "")
        // A minus sign only makes sense as the first character.
        next = next.slice(0, 1) + next.slice(1).replace(/-/g, "")
        const canonical = normalizeAmount(next)
        setText(next)
        setSeen(canonical)
        onValueChange(canonical)
      }}
      onFocus={(e) => {
        const input = e.currentTarget
        if (window.matchMedia("(pointer: coarse)").matches) {
          // Deferred: the tap that gives focus places the caret right after
          // the focus event, which would undo a selection made here.
          window.setTimeout(() => {
            if (document.activeElement === input) input.select()
          }, 0)
        } else {
          input.select()
        }
        onFocus?.(e)
      }}
      onBlur={(e) => {
        // Show how the text was understood: "2.500" is kept as 2.5, and it
        // reads "2,500" once the field is left, not like two thousand five
        // hundred.
        setText(toDisplay(value))
        onBlur?.(e)
      }}
    />
  )
}

export { AmountInput }
