# Licensing

Maintainer decisions of 2026-12-26 (#3): software and hardware first, documentation and data the same day.

| Content | Licence | Text |
|---------|---------|------|
| Software: source code, tests, tools, firmware, build scripts | GPL-3.0-or-later | [LICENSE](LICENSE), [LICENSES/GPL-3.0-or-later.txt](LICENSES/GPL-3.0-or-later.txt) |
| Own hardware design files (schematics, PCB, mechanical) | CERN-OHL-S-2.0 | [LICENSES/CERN-OHL-S-2.0.txt](LICENSES/CERN-OHL-S-2.0.txt) |
| Documentation (`docs/`, `*.md` outside `LICENSES/`) | CC-BY-SA-4.0 | [LICENSES/CC-BY-SA-4.0.txt](LICENSES/CC-BY-SA-4.0.txt) |
| Data (`hardware/registry.json`, `hardware/pool.json`, `hardware/boards/`, `hardware/builds/`, `contracts/` incl. `contracts/examples/` and `contracts/hqf-examples/`) | GPL-3.0-or-later, like the software | [LICENSES/GPL-3.0-or-later.txt](LICENSES/GPL-3.0-or-later.txt) |

Source files carry SPDX headers:

```
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
```

Hardware design files use `SPDX-License-Identifier: CERN-OHL-S-2.0` where the format allows comments; otherwise this file is authoritative.

Third-party material (manuals, firmware, datasheets) is not included unless its licence permits it, and keeps its own licence. Bundled third-party data: `data/cty/` holds the AD1C Country Files CTY.CSV (#31) under its own MIT (Expat) licence in [data/cty/LICENSE.CTY](data/cty/LICENSE.CTY), with its origin in [data/cty/SOURCE.md](data/cty/SOURCE.md). By contributing, you agree that your contribution is licensed under the licence that applies to its path, as listed above. Code snippets in documentation are CC-BY-SA-4.0 like the rest of it; CC-BY-SA-4.0 material may be adapted into GPL-3.0 code, not the other way round. Documentation is attributed as "DH0KP-BORG contributors, https://github.com/dh0kp/DH0KP-BORG", with a link to the licence. The licence texts in `LICENSES/` keep their own terms.
