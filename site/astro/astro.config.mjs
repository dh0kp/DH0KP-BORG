// SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
// Astro only as a static layout renderer (ADR-0020, #25): it reads the staging
// directory of `tools/build_site.py --stage` (BORG_STAGE) and wraps each escaped
// fragment in the layout. No integrations, no client JavaScript, no server output.
import { defineConfig } from "astro/config";

export default defineConfig({
  output: "static",
  integrations: [],
  compressHTML: false,
  prefetch: false,
  devToolbar: { enabled: false },
  build: { format: "file", inlineStylesheets: "never" },
});
