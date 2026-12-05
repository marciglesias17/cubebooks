import type { Metadata, Viewport } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import { Toaster } from "@/components/ui/sonner";
import "./globals.css";

const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

// iOS startup images (public/splash, generated: white canvas with the
// wordmark centred). iOS only uses one whose media query matches the device
// exactly, so there is one per iPhone screen size, portrait only.
const STARTUP_SCREENS: [width: number, height: number, ratio: number][] = [
  [375, 667, 2], // SE 2/3, 8
  [414, 896, 2], // XR, 11
  [375, 812, 3], // X, XS, 11 Pro, 12/13 mini
  [414, 896, 3], // XS Max, 11 Pro Max
  [390, 844, 3], // 12, 13, 14, 16e
  [428, 926, 3], // 12/13 Pro Max, 14 Plus
  [393, 852, 3], // 14 Pro, 15, 15 Pro, 16
  [430, 932, 3], // 14 Pro Max, 15 Plus, 15 Pro Max, 16 Plus
  [402, 874, 3], // 16 Pro, 17, 17 Pro
  [440, 956, 3], // 16 Pro Max, 17 Pro Max
  [420, 912, 3], // Air
];

export const metadata: Metadata = {
  title: "CubeBooks",
  description: "Contabilidad y facturación",
  // PWA: installed-app appearance on iOS (manifest covers the rest). The
  // apple-touch-icon comes from app/apple-icon.png (iOS ignores manifest
  // icons and paints transparent pixels black, so that file is opaque).
  appleWebApp: {
    capable: true,
    title: "CubeBooks",
    // "default": the page starts below the status bar, which iOS draws with
    // dark text on the page background. With "black-translucent" the page
    // ran under the clock and the clock was white on white.
    statusBarStyle: "default",
    startupImage: STARTUP_SCREENS.map(([width, height, ratio]) => ({
      url: `/splash/iphone-${width}x${height}@${ratio}x.png`,
      media: `(device-width: ${width}px) and (device-height: ${height}px) and (-webkit-device-pixel-ratio: ${ratio}) and (orientation: portrait)`,
    })),
  },
  // Next only emits the standard "mobile-web-app-capable" for
  // appleWebApp.capable. iOS versions that predate it need the Apple name to
  // honour the status bar style and the startup images above.
  other: { "apple-mobile-web-app-capable": "yes" },
};

export const viewport: Viewport = {
  // Matches the page background (the app has no dark theme).
  themeColor: "#ffffff",
  // Let content extend behind the iOS notch/home indicator; the app shell
  // compensates with safe-area padding where needed.
  viewportFit: "cover",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="es"
      className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="min-h-full flex flex-col">
        {/* Open tabs from a previous deploy reference chunks that no longer
            exist; when one fails to load, force a single full reload instead
            of leaving dead buttons around. Turbopack's runtime words it
            "Failed to load chunk …", Safari "Importing a module script
            failed". The guard flag stops a reload loop when the chunk is
            really gone; it is dropped a few seconds after a page loads fine,
            so a later deploy in the same session can reload again. */}
        <script
          dangerouslySetInnerHTML={{
            __html: `(function(){var K="cb-chunk-reload",R=/ChunkLoadError|Loading chunk|Failed to load chunk|dynamically imported module|Importing a module script failed/;function g(){try{return sessionStorage.getItem(K)}catch(e){return "1"}}function h(m){if(R.test(m)&&!g()){try{sessionStorage.setItem(K,"1")}catch(e){return}location.reload()}}window.addEventListener("error",function(e){h((e&&e.message)||"")},true);window.addEventListener("unhandledrejection",function(e){var r=e&&e.reason;h(String((r&&r.message)||r||""))});window.addEventListener("load",function(){setTimeout(function(){try{sessionStorage.removeItem(K)}catch(e){}},10000)});})();`,
          }}
        />
        {children}
        <Toaster richColors />
      </body>
    </html>
  );
}
