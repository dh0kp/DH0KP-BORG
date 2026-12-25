# ADR-0003: Versioned capability manifests with evidence gates
Status: proposed (#1).

Modules describe their capabilities in a JSON manifest (`borg.capability-manifest`, schema v1) that does not depend on any transport. Each capability carries an interface name and version, a safety class with a mandatory fail-safe default, a reference to its local guard, and an evidence-backed status. A standard-library validator enforces the safety and evidence rules, so CI needs no third-party packages. Consequences: core, firmware and the website (#25) share one status source. Simulation cannot be reported as physical acceptance. Manifests do not replace runtime guard enforcement (#5) or hardware interlocks.
