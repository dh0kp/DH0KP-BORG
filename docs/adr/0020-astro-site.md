# ADR-0020: Astro as the static site generator for the public website
Status: proposed (#25). Stage A (ADR-0016): documentation and one registry entry only. No Astro code, no `package.json`, no workflow change. The operator decided "Astro: ja" on 2026-12-31 in #25.

## Context
- **What exists:** the public website is live on GitHub Pages. `tools/build_site.py` (Python standard library only) builds it from `site/manifest.json`, and `.github/workflows/pages.yml` publishes it (docs/SITE.md).
- **Why Astro:** operator decision of 2026-12-31 in #25. Open parts of #25 (DE/EN pages, a journal, device profiles, a status snapshot) need layouts, shared components and more than one page type. Writing these as Python string templates in `build_site.py` does not scale. Astro is a static site generator that renders `.astro` components to plain HTML at build time.
- **What must not regress.** Each rule below holds today and is tested in `tests/test_build_site.py`:
  1. **Only approved pages are published.** `site/manifest.json` is the single list of what goes out. Pending pages appear only in a local `--include-pending` preview.
  2. **sha256 release binding.** An approved source whose bytes no longer match its `sha256` fails the build (exit 3).
  3. **Public gate.** `borg.publicgate` scans every source as raw text and every output file, with no allowlist (exit 1).
  4. **No controls.** No JavaScript, no forms or other control elements, no event handlers, no `javascript:` URLs, no meta refresh, no monitor/control paths, no tailnet, loopback, private or CGNAT addresses, no WebSocket URLs, and only the allowed file types (`check_no_controls`, exit 5). Each page sets the CSP `default-src 'none'; style-src 'self'`.
  5. **Offline link and accessibility checks** (`check_site`, exit 4). No network request at check time.
  6. **A PR never deploys.** `pages.yml` runs only on a push to `main` and on manual dispatch.
  7. **Actions pinned by SHA**, with write permissions (`pages`, `id-token`) only in the deploy job.
  8. **Fail closed.** A failed build publishes nothing, and the previous deployment stays online.

## Decision

### 1. Astro only as a static site generator
- `output: 'static'`. No server output, no adapter, no SSR, no API routes, no middleware.
- **Zero client JavaScript:** no islands, no `client:*` directives, no hydration, no UI framework integration (React, Svelte, Vue and so on), no `<script>` in components, no view transitions or client router, no prefetch.
- No `astro:assets` image pipeline, no web fonts, no `public/` files other than the allowed types of `check_no_controls` (so no `favicon.svg`).
- `build.inlineStylesheets: 'never'`: Astro may otherwise inline small CSS as `<style>`, which the CSP `style-src 'self'` blocks. The stylesheet stays one local file.
- Telemetry off: `ASTRO_TELEMETRY_DISABLED=1` in every build, local and CI.
- The Markdown sources stay where they are. Nothing is moved into an Astro content directory.

### 2. Which tool is the gate: two options
**Option A: Astro renders the Markdown.** `build_site.py` validates the manifest, checks the hashes, runs the gate on the sources and copies the approved sources byte for byte into a staging directory. Astro reads only that directory and converts the Markdown with its own pipeline (remark, rehype, Shiki).
- For: uses Astro's Markdown features (content collections, syntax highlighting).
- Against: Astro's Markdown passes raw HTML through, while `build_site.py` shows it as text. Link rewriting (links to unreleased pages and repository files become plain text) and the one-to-one heading mapping would have to be rebuilt as remark/rehype plugins, in JavaScript, with more dependencies. Shiki writes inline `style` attributes. The release logic would then exist in two languages, and the tested converter would be replaced by untested code.

**Option B: `build_site.py` stays the gate and the converter; Astro only renders the layout.** `build_site.py` does everything it does today up to and including the Markdown conversion and the source gate. In a new staging mode it writes, for the approved pages only, the converted and HTML-escaped body fragments and one data file with output path, title and navigation order. Astro reads only that staging directory and wraps each fragment in its layouts (head with CSP, navigation, footer, later DE/EN and page types). After the Astro build, `build_site.py` runs its output checks on Astro's output.
- For: one implementation of the release rules, the hash check and the escaping, the one already tested. Astro gets no access to the repository sources and does not decide what is published. Raw HTML in a source stays text. Fewer dependencies (no Markdown plugins, no Shiki).
- Against: Astro's Markdown features stay unused. A fragment is inserted with `set:html`; that is safe only because the fragment comes from the escaping converter, and the output checks run again after Astro.

**Chosen: Option B.** Reasons: the manifest and `build_site.py` stay the single source of what is published; no release or escaping rule is reimplemented; Astro never sees a pending page in a normal build; every output check runs unchanged on the final files. If Astro's own Markdown is wanted later, that is a new ADR, and Option A's gaps (raw HTML, link rewriting, inline styles) must be closed first.

### 3. Build flow
1. Public gate: `python3 -I tools/public_gate.py` (unchanged).
2. `build_site.py` in staging mode: manifest validation (exit 2), hash check (exit 3), conversion, gate on sources and fragments (exit 1). The staging directory is outside the Astro output.
3. Astro build from the staging directory into `_site`.
4. `build_site.py` in check mode on `_site`: public gate on every output file (exit 1), `check_no_controls` (exit 5), `check_site` (exit 4), in that order, as today. Any finding fails the job, and nothing is uploaded.
5. `test -f _site/index.html`, upload, deploy (unchanged).
- `--include-pending` stays a local preview only. The preview banner and `noindex` come from the staging data, and CI never builds a preview.
- Staging format (step 3): `fragments/<output path>` with each escaped body, and `pages.json` (format version 1, keys sorted, two-space indent) with `version` and, per approved page in navigation order, `path`, `title`, `nav`, `source`, `sha256`, `approved_on`, `approved_by`, `fragment` and `fragment_sha256`. Specified in docs/SITE.md. Format 1 has no preview; preview data needs a new format version.

### 4. Dependency policy
- **Node:** one major and minor version pinned in the repository (`.nvmrc` or `.node-version`, the same value in `engines`). CI uses `actions/setup-node` pinned by SHA with `node-version-file`. Astro 7.5.5 declares `"node": ">=22.23.4"` in `packages/astro/package.json` at tag `astro@7.5.5`; the pinned Node must satisfy the `engines` field of the pinned Astro.
- **Lockfile:** `package-lock.json` is committed. CI installs only with `npm ci --ignore-scripts --no-audit --no-fund`. No `npm install` in CI, no install scripts, no global packages.
- **Direct dependencies:** `astro` only, at an exact version (no `^` or `~`). Each direct dependency gets an entry in `contracts/upstream-registry.v1.json`. Its licence is verified against the upstream licence file at the pinned tag before it moves to `evaluated` (ADR-0005). MIT is expected. First reading for `astro` (2026-12-31, GitHub API, nothing downloaded from npm): at tag `astro@7.5.5` (commit `3ecde7aad89fc30c4cf678a70a77bfac866f6360`) the repository `LICENSE` (sha256 `4aa72be797aad0e5e21827eaae6a1df9e122d7a401f07d2c308a6b9a5f0e1278`) holds three MIT texts: Astro's own, and those for the parts of `packages/astro` and `packages/create-astro` taken from SvelteKit and Vite. `packages/astro/package.json` says `"license": "MIT"`. GitHub's detection says `NOASSERTION`. The entry stays `discovered` (`verified: false`) until the pinning PR records this as licence evidence at the pinned tag.
- **Transitive dependencies:** `package-lock.json` records a `license` for each package. A stdlib check (a later PR) reads the lockfile and fails on a package without a licence or with one outside an allowlist (MIT, ISC, BSD-2-Clause, BSD-3-Clause, Apache-2.0, 0BSD, BlueOak-1.0.0 and the like; anything else is a decision per package). The lockfile field is metadata, not a verified licence; this check is a hint, not a licence decision.
- **Network:** at build time only `npm ci` from the lockfile against the npm registry. The Astro build and every check run without network access: telemetry off, no remote fonts, images or data. A later PR may enforce this on the runner (for example by running the build in a network namespace).
- **Updates:** Dependabot version updates for `npm` in the Astro directory, weekly, pull requests only, plus security updates. Each update PR goes through the normal review with its lockfile diff, the licence check and the full output checks. Without Dependabot, the lane updates manually once a month and after each Astro security advisory. An update never merges itself.
- **No cache in the deploy workflow:** `pages.yml` does not use `setup-node` caching or `actions/cache`, so a poisoned cache cannot reach the published site.

### 5. CI
- `pages.yml`: the Node setup, `npm ci` and the Astro build run in the build job after the public gate and after the staging step. The check step runs after the Astro build and fails closed. The build job keeps `contents: read` only. The deploy job keeps only `pages: write` and `id-token: write` and still runs only `deploy-pages`. All new actions are pinned by SHA.
- `ci.yml` (pull requests): runs the same staging, Astro build and checks so that a PR shows whether the site would build. It never uploads or deploys. PR code, including its lockfile, runs only on the GitHub-hosted runner without hardware (AGENTS.md).
- `tests/test_build_site.py` keeps checking the triggers, the pinning and the permissions, and in addition the Astro config (`output: 'static'`, no integrations, `inlineStylesheets: 'never'`), `--ignore-scripts` and the order of the steps.

## Consequences
- **Supply chain:** Astro 7.5.5 alone declares 52 dependencies of its own (for example Vite, Rolldown, Shiki, SVGO) and `sharp` as an optional one, and many more transitive ones. Any of them can be compromised. Mitigations: exact lockfile, `--ignore-scripts`, no network during the build, output checks that do not trust Astro, minimal deploy permissions, reviewed updates. What remains: a compromised package can change the HTML within the rules, or leak the build job's read token while `npm ci` runs. The output checks catch scripts, controls and private addresses, not wrong text.
- **Larger CI:** `npm ci` and the Astro build add time and download volume to every Pages run and every PR run. The `timeout-minutes` of the build job may need to rise.
- **Node on the PR runner:** `ci.yml` needs Node and a full `npm ci` for every PR. A PR can change the lockfile; the hosted runner is acceptable for that, a hardware-attached or networked lab runner never is. The local review host does not need Node to review a PR; only someone who wants a local Astro preview does.
- **Two languages:** the site build needs Python and Node. Python stays the authority for publication.
- **Licence of the output:** Astro is used as a build tool. The published pages contain BORG's text and BORG's layout. Whether any Astro code ends up in the output (it should not, with zero client JS) is checked by `check_no_controls`, which refuses every `.js` file.

### Rollback
- The current Python renderer in `build_site.py` stays, with its tests, until the Astro build has run in production for at least one release cycle and a separate PR removes it.
- Rollback is a reviewed PR that switches the build step in `pages.yml` back to `python3 -I tools/build_site.py --out _site`. There is no automatic fallback: a failed Astro build publishes nothing and the previous deployment stays online, so a broken Astro pipeline cannot go unnoticed behind a silent switch.

### Migration (small PRs, each with its own review)
- [x] 1. This ADR and the registry entry `withastro-astro` (`discovered`).
- [x] 2. `build_site.py --check DIR`: run the output gate, `check_no_controls` and `check_site` on an existing directory, with the existing exit codes. Tests. No change to the published site.
- [x] 3. `build_site.py --stage DIR`: write the approved fragments and the page data. The existing `--out` build uses the same code path, so the live site stays byte identical. Tests.
- [x] 4. Astro project (directory, exact `astro` version, `package-lock.json`, Node pin, `astro.config.mjs`, one layout reproducing today's page). Registry entry to `evaluated`: licence verified at the pinned tag, compatibility decided, integration `package`. Local build only, no workflow change. Done on 2027-01-02 in `site/astro/` (see docs/SITE.md, "Astro build"). Astro 7.5.5 exact, 283 packages in the lockfile, Node 22.24.0. The output of the 9 released pages equals the Python build byte for byte except `<!DOCTYPE html>` for `<!doctype html>` (Astro writes the doctype itself; HTML ignores its case), and `--check` passes on it.
- [x] 5. Stdlib licence check over `package-lock.json`, in the test suite. Done on 2027-01-02: `borg.npm_licences`, `tests/test_npm_licences.py`. Allowlist of permissive licences plus one decision per package and exact expression for the LGPL-3.0-or-later packages of sharp/libvips (optional, no image pipeline) and the MPL-2.0 packages of lightningcss (build-time CSS tool, not modified or redistributed). A decision no package needs any more fails the test too.
- [x] 6. `ci.yml`: Node pinned by SHA, `npm ci --ignore-scripts`, stage, Astro build, check. No deploy. Done on 2027-01-02: job `site-astro` with the official Node image pinned by digest (the same one as the local build), the Astro build in `docker run --network=none`, then `--check` and a `diff -r` against the Python build that allows only the case of the doctype.
- [x] 7. `pages.yml`: switch the build to stage, Astro, check. Show the output difference against the Python build in the PR. Registry entry to `approved-for-simulation` with simulation evidence; `integrated` once the CI run is recorded. Done on 2027-01-02: the build job runs the steps of `site-astro` and uploads `site/astro/dist`. It fails before the upload if the output differs from `--out` in more than the case of the doctype. The registry entry is `approved-for-simulation`, with the CI job as simulation evidence. `integrated` follows once a Pages run with Astro is recorded.
- [ ] 8. Dependabot configuration for `npm` (or a recorded manual update plan).
- [ ] 9. After one release cycle: remove the Python renderer in a separate PR, or keep it as the documented rollback.
- [ ] 10. docs/SITE.md describes the Astro build in each PR that changes it.

## Stage and requirement classes (ADR-0016)
- **Stage:** A throughout. Website build and publication involve no hardware, no RF and no station access. Nothing here opens a gate.
- **Legal requirement:** keep the licence notices of the dependencies where they are redistributed (MIT and the other lockfile licences); BORG ships no dependency code on the site. No personal data of third parties and no tracking on the published pages (data protection); Astro telemetry is off. These bind always.
- **Operator contract:** Astro as the generator (#25, 2026-12-31). Only approved pages are published, and a release is a reviewed manifest edit by the operator or by the lane under the operator's mandate (#25, 2026-12-31). No controls and no reference to the station network on the public site (#25, 2026-12-31). A PR never deploys. Independent review before each merge. The lane does not loosen these by PR.
- **Voluntary quality standard:** SHA-pinned actions, the committed lockfile, `--ignore-scripts`, the Node pin, no network during the build, the lockfile licence check, the offline link and accessibility subset, Dependabot or the manual update plan, the rollback path and the ADR format. These may be adjusted by PR with independent review.

## Kurzfassung (DE)
Astro wird reiner Static-Site-Generator: `output: 'static'`, kein Client-JavaScript, keine Islands, keine Hydration, Telemetrie aus. Gewählt ist Option B: `build_site.py` bleibt Gate und Markdown-Konverter (Manifest, sha256-Bindung, öffentliches Gate) und stellt nur freigegebene, escapte Seiteninhalte bereit; Astro rendert nur das Layout. Danach laufen Gate, `check_no_controls` und `check_site` auf der Astro-Ausgabe und brechen bei jedem Befund ab. Node ist gepinnt, `package-lock.json` liegt im Repo, Installation nur mit `npm ci --ignore-scripts`, kein Netz beim Build außer `npm ci`. Ein PR deployt nie, Actions bleiben per SHA gepinnt, der Deploy-Job behält nur `pages: write` und `id-token: write`. Rückweg: der Python-Renderer bleibt, Umschalten per geprüftem PR. Stufe A; diese ADR enthält keinen Code und gibt nichts frei.
