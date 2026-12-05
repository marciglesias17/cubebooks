/**
 * Full page navigation to a path of this app (not a client-side transition).
 *
 * Used where the whole page must be rebuilt on purpose: after switching or
 * deleting an organization, or after logging out, so no client state from the
 * previous context survives. The URL is resolved against the current origin
 * so it is not a relative literal, which `@next/next/no-location-assign-relative-destination`
 * rejects for ordinary navigations.
 */
export function fullNavigate(path: string): void {
  window.location.assign(new URL(path, window.location.origin).href);
}
