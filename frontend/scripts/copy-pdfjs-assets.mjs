// Copies the pdf.js runtime assets (image decoders, standard fonts, character
// maps) from node_modules into public/pdfjs, where the touch PDF viewer
// (components/app/pdf-viewer.tsx) loads them by URL. Runs before `dev` and
// `build`; the output is git-ignored and always matches the installed version.

import { cpSync, rmSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const source = join(root, "node_modules", "pdfjs-dist");
const target = join(root, "public", "pdfjs");

rmSync(target, { recursive: true, force: true });
for (const dir of ["wasm", "standard_fonts", "cmaps"]) {
  cpSync(join(source, dir), join(target, dir), { recursive: true });
}
