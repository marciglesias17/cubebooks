import type { MetadataRoute } from "next";

export default function manifest(): MetadataRoute.Manifest {
  return {
    // Stable identity: without an explicit id the installed app is keyed by
    // start_url, so changing that later would look like a different app.
    id: "/",
    name: "CubeBooks",
    short_name: "CubeBooks",
    description: "Contabilidad y facturación",
    lang: "es",
    start_url: "/",
    scope: "/",
    display: "standalone",
    background_color: "#ffffff",
    theme_color: "#ffffff",
    icons: [
      { src: "/icon.svg", sizes: "any", type: "image/svg+xml", purpose: "any" },
      // Opaque PNGs. The "any" ones show the cube at full size; launchers
      // that mask icons (Android) crop to a circle or squircle, so the
      // maskable one keeps the cube inside the central 80 % safe zone.
      { src: "/icon-192.png", sizes: "192x192", type: "image/png", purpose: "any" },
      { src: "/icon-512.png", sizes: "512x512", type: "image/png", purpose: "any" },
      {
        src: "/icon-maskable-512.png",
        sizes: "512x512",
        type: "image/png",
        purpose: "maskable",
      },
    ],
  };
}
