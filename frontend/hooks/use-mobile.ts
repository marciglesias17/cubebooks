import { BELOW_MD, useMediaQuery } from "@/hooks/use-media-query"

/** True on the phone layout (below Tailwind's `md`, 768px). */
export function useIsMobile() {
  return useMediaQuery(BELOW_MD)
}
