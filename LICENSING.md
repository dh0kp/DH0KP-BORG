# Licensing

Maintainer decision of 2026-12-26 (#3).

| Content | Licence | Text |
|---------|---------|------|
| Software: source code, tests, tools, firmware, build scripts | GPL-3.0-or-later | [LICENSE](LICENSE), [LICENSES/GPL-3.0-or-later.txt](LICENSES/GPL-3.0-or-later.txt) |
| Own hardware design files (schematics, PCB, mechanical) | CERN-OHL-S-2.0 | [LICENSES/CERN-OHL-S-2.0.txt](LICENSES/CERN-OHL-S-2.0.txt) |
| Documentation (`docs/`, `*.md`) and data (`hardware/registry.json`, `contracts/`) | **open**, decision pending in #3 | none |

Source files carry SPDX headers:

```
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
```

Hardware design files use `SPDX-License-Identifier: CERN-OHL-S-2.0` where the format allows comments; otherwise this file is authoritative.

Third-party material (manuals, firmware, datasheets) is not included unless its licence permits it, and keeps its own licence. By contributing, you agree that your contribution is licensed under the licence that applies to its path, as listed above. For paths whose licence is still open (documentation and data), contributions are accepted on the basis that they will be licensed under the licence the maintainer decides in #3. Until then, no licence is granted for them.
