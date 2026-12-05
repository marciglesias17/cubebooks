// Emoji flag for an ISO-3166 alpha-2 country code, labelled with the Spanish
// country name for screen readers. Renders nothing for unknown codes.

import { findByCode, flagEmoji } from "@/lib/countries";

export function Flag({ code, className }: { code: string; className?: string }) {
  const emoji = flagEmoji(code);
  const country = findByCode(code);
  if (!emoji || !country) return null;
  return (
    <span role="img" aria-label={country.name} className={className}>
      {emoji}
    </span>
  );
}
