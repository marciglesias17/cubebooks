import type { Metadata } from "next";

// A signing link is a capability handed to one counterparty. It must never end
// up in a search index.
export const metadata: Metadata = {
  robots: { index: false, follow: false },
  title: "Firmar documento",
};

export default function SignLayout({ children }: { children: React.ReactNode }) {
  return children;
}
