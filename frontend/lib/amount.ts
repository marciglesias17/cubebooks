// Parsing of amounts as people type them. No dependencies on purpose: this is
// shared by plain pages and by input components.
//
// Why it exists: the decimal keypad of an iPhone set to Spanish only has a
// comma, and Number("12,50") is NaN, which the forms used to turn into 0.

type AmountParts = { negative: boolean; whole: string; fraction: string };

/**
 * Split typed text into sign, whole digits and fraction digits following the
 * rules documented on parseAmount, or null when it is not made of digits and
 * separators only.
 * Single source of the separator rule for parseAmount and normalizeAmount.
 */
function splitAmount(input: string): AmountParts | null {
  let text = input.replace(/\s/g, "");
  let negative = false;
  if (text.startsWith("-") || text.startsWith("+")) {
    negative = text.startsWith("-");
    text = text.slice(1);
  }
  if (!/^[\d.,]+$/.test(text) || !/\d/.test(text)) return null;

  const lastComma = text.lastIndexOf(",");
  const lastDot = text.lastIndexOf(".");
  let cut = Math.max(lastComma, lastDot);
  if (cut !== -1) {
    const separator = text[cut];
    const onlyOneKind = separator === "," ? lastDot === -1 : lastComma === -1;
    // "1.234.567": the same separator several times can only group thousands.
    if (onlyOneKind && text.indexOf(separator) !== cut) cut = -1;
  }
  const whole = (cut === -1 ? text : text.slice(0, cut)).replace(/[.,]/g, "");
  const fraction = cut === -1 ? "" : text.slice(cut + 1);
  return { negative, whole, fraction };
}

/**
 * Canonical form of an amount WHILE it is being typed: same separator rules as
 * parseAmount but the fraction is kept as typed (no padding, no rounding), so
 * a controlled input can round-trip it on every key press.
 *
 *   normalizeAmount("12,5")  → "12.5"
 *   normalizeAmount("12,")   → "12"
 *   normalizeAmount(",5")    → "0.5"
 *   normalizeAmount("-")     → ""
 *
 * Returns "" when the text holds no number yet.
 */
export function normalizeAmount(input: string): string {
  const parts = splitAmount(input);
  if (!parts) return "";
  const { negative, whole, fraction } = parts;
  return `${negative ? "-" : ""}${whole || "0"}${fraction ? `.${fraction}` : ""}`;
}

/**
 * Parse a typed amount into a canonical dot-decimal string, or null when the
 * text is not a number.
 *
 *   parseAmount("12,50")    → "12.50"
 *   parseAmount("12.50")    → "12.50"
 *   parseAmount("1.234,56") → "1234.56"
 *   parseAmount("1,234.56") → "1234.56"
 *   parseAmount("-3")       → "-3.00"
 *   parseAmount("")         → null
 *   parseAmount("12abc")    → null
 *   parseAmount("1.250")    → null   (1250 or 1.25? see below)
 *
 * Rules: whitespace is ignored; the LAST "," or "." is the decimal separator
 * and any earlier one is a thousands separator; a separator repeated with no
 * other kind present ("1.234.567") is thousands only.
 *
 * The result always carries exactly `decimals` fraction digits (default 2, the
 * shape the API expects for money), padded with zeros. Nothing is ever
 * rounded: text with more fraction digits than `decimals` is not an amount and
 * gives null. That is what catches a lone "1.250" in a money field, which
 * would otherwise read as 1.25 when the Spanish way of writing one thousand
 * two hundred and fifty was meant; the form shows it as invalid and the user
 * settles it with "1250" or "1,25". Pass a larger `decimals` for quantities
 * ("0,125" → "0.125" with decimals = 3).
 */
export function parseAmount(input: string | null | undefined, decimals = 2): string | null {
  if (input == null) return null;
  const parts = splitAmount(input);
  if (!parts) return null;
  const { negative, whole, fraction } = parts;
  if (fraction.length > decimals) return null;

  const wholeOut = whole.replace(/^0+(?=\d)/, "") || "0";
  const fractionOut = fraction.padEnd(decimals, "0");
  const isZero = !/[1-9]/.test(whole + fraction);
  return `${negative && !isZero ? "-" : ""}${wholeOut}${decimals > 0 ? `.${fractionOut}` : ""}`;
}
