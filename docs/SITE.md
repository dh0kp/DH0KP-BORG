<!--
SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
SPDX-License-Identifier: CC-BY-SA-4.0
-->
# Static site build (#25)

Status: ADR-0016 **Stage A** (development, no hardware, no RF). The operator released publication via GitHub Pages on 2026-12-31 (#25). `.github/workflows/pages.yml` publishes the released pages; it does nothing until Pages is enabled in the repository settings with source "GitHub Actions". A successful build is not a release: only entries marked `approved` in the manifest are published.

```sh
python3 tools/build_site.py --out DIR                    # approved pages only
python3 tools/build_site.py --out DIR --include-pending  # local preview only
python3 tools/build_site.py --hash SOURCE                # sha256 for a release record
python3 tools/build_site.py --stage DIR                  # fragments + pages.json for a layout renderer
python3 tools/build_site.py --check DIR                  # output checks on an existing DIR, builds nothing
```

Tool: `tools/build_site.py` (Python standard library only). Tests: `tests/test_build_site.py`.

## Release rule
- Only pages listed in `site/manifest.json` are built. Nothing else from the repository goes into the output.
- Each entry has `source` (a relative `.md` path inside the repository), `title` (one line, at most 80 characters) and `release`: `"pending"` or `"approved"`. A pending entry has exactly these three keys.
- An approved entry also carries its release record, and exactly these keys: `sha256` (64 lowercase hex digits, the SHA-256 of the exact source bytes at the time of release), `approved_on` (an ISO date, `YYYY-MM-DD`) and `approved_by` (free text, one line, at most 80 characters, for example `"operator"`). An approved entry without any of them, or with a malformed value, makes the manifest invalid (exit 2).
- A normal build contains only `approved` pages. Every entry starts as `pending`. Setting an entry to `approved` is the operator's release of that page, made in a reviewed PR.
- Per #25 section 5 a changed source needs a new release. The build enforces this: if the bytes of an approved source no longer match its `sha256` (any byte counts, line endings and whitespace included), the build fails with exit 3, names each changed page and says it needs a new release. It writes nothing and removes its staging directory. Pending pages are not hashed or checked.
- With no approved page, the build writes nothing and says so (exit 0).
- `--include-pending` is for a local preview only. It also builds the pending pages and puts a visible `PREVIEW — not released` banner and `noindex` on every page. An approved page whose source changed does not fail a preview: it gets a second banner `source changed since release — needs a new release`, and the build names it on stderr. Never publish a preview.

## Releasing a page

Who may release (operator decision 2026-12-31, #25): the operator, and the lane under the operator's mandate. The lane may release a changed page again in a PR of its own, merged only on the independent review's "Tests: ok" and "VERDIKT: OK". Such entries carry `approved_by: "lane (operator mandate 2026-12-31)"`.
Approval stays a human edit of `site/manifest.json`; no tool writes the manifest.
1. Review the source page as it will be published (for example with a `--include-pending` preview) and do the privacy and rights review of #25 section 5.
2. Run `python3 tools/build_site.py --hash SOURCE`, for example `--hash docs/ROADMAP.md`. It prints `<sha256>  SOURCE` (the `sha256sum` format) on stdout. It only reads: `SOURCE` must be listed in the manifest, and the manifest is parsed but not validated, so it also works while an entry is half edited.
3. In the entry, set `"release": "approved"` and add `"sha256"` (the printed value), `"approved_on"` (today's date) and `"approved_by"`.
4. Run `python3 tools/build_site.py --out DIR` and check it exits 0. Commit the source and the manifest entry together in a reviewed PR.
5. After any later change to the source, the normal build fails with exit 3 until the page is released again: repeat steps 1 to 4 with the new text. To withdraw a page instead, set it back to `"pending"` and remove the three release keys.

The hash only proves that the built text is the text that was approved. It is not a signature: anyone who can edit the manifest can also change the hash, so the release still depends on reviewing the PR that changes the manifest.

## Publishing (GitHub Pages)
`.github/workflows/pages.yml` runs on every push to `main` and on manual dispatch, never for pull requests, so code from a fork never reaches the deploy job.
1. It runs the public gate, then `tools/build_site.py --stage`, the Astro build and `--check` (see "Published build (step 7)" below). The final build contains approved pages only and never uses `--include-pending`. The Astro output must equal `--out` except the case of the doctype, or nothing is uploaded.
2. A failed build publishes nothing, and the previous deployment stays online. Exit 3 means a released source has changed and needs a new release. Exit 5 means a control element was found.
3. The site is uploaded with `upload-pages-artifact` and deployed with `deploy-pages`. `configure-pages` is not used: it needs Pages rights in the build job, and the site uses relative links only, so no base path is needed. Write permissions (`pages`, `id-token`) exist only in the deploy job.
4. Every action is pinned to a commit SHA. `tests/test_build_site.py` checks the pinning, the triggers, the build command and the permissions.

The site has no server side and no connection to the station. Monitor, PTT and node control stay on the tailnet (see "No controls on the public site").

## Fail closed
- Exit 2: the manifest is missing, not valid JSON or not valid (unknown key, bad release value, absolute path, `..`, not `.md`, duplicate, missing source, a symlink out of the repository), or `--out` is a non-empty directory that is not an earlier build (marker file `.borg-site`). Such a directory is left untouched.
- The site is written to a staging directory next to `--out`. Then the public gate (`borg.publicgate`, docs/PUBLIC_GATE.md) scans every source page as raw text and every output file. Escaping turns quotes into `&quot;`, so the raw source is scanned as well. The repository allowlist is not applied: the build has no exceptions.
- Exit 1: any finding. The findings are printed masked, the staging directory is deleted and nothing is left at `--out`. An earlier build at `--out` is removed before the new build starts, so after a failure there is no stale site either.
- Exit 3: an approved source changed since its release (see above). The staging directory is deleted and nothing is left at `--out`.
- Exit 5: an output file holds a control element or a reference to the private station network (see "No controls on the public site" below). Each finding is printed as `build_site: controls: FILE[:LINE]: RULE`, without the matched text. The staging directory is deleted and nothing is left at `--out`.
- Exit 4: the link or accessibility checks below found a problem in a generated page. Each problem is printed (`build_site: check: PAGE[:LINE]: ...`), the staging directory is deleted and nothing is left at `--out`.
- Order: gate (exit 1), then the control check (exit 5), then the link and accessibility checks (exit 4). The first stage with a finding decides; later stages do not run. Check messages quote hrefs unmasked, so they are only printed once the gate and the control check have passed.
- Each source is read once; the hash check, the page and the gate scan of the output all use those same bytes. The gate scans the source file once more as raw text.
- Exit 0: the staging directory is renamed to `--out`.

## Stage and check modes (ADR-0020)
See also "Astro build" below.

Steps 2 and 3 of the migration in [ADR-0020](adr/0020-astro-site.md). Both modes are used by `site-astro` in `ci.yml` and by `pages.yml` (steps 6 and 7).

### `--stage DIR`
- Writes, for the approved pages only, the escaped body fragments and one data file, `pages.json`, for a layout renderer (later Astro). It writes no layout, no stylesheet and no complete page.
- Same gate as the build: manifest validation (exit 2), the sha256 release check (exit 3) and the conversion are the function `convert_pages`, which `--out` uses as well. Pending pages are never staged, and links to them are plain text as in a normal build. A changed approved source fails with exit 3 and nothing is staged. `--include-pending` with `--stage` is refused, so a preview is never staged. With no approved page nothing is staged (exit 0).
- Checks before anything is left at DIR: the public gate on every source (raw text) and on every staged file, `pages.json` included (exit 1), then `check_no_controls` on the fragments (exit 5). There is no link check: fragments are not pages; it runs in `--check` on the final output.
- DIR is handled like `--out`: written to a temporary directory next to it and renamed on success, deleted on any failure. A non-empty DIR without the marker `.borg-stage` is refused (exit 2) and left untouched. A site build (marker `.borg-site`) is not a stage and a stage is not a site build, so neither replaces the other.
- Layout of DIR:
  - `.borg-stage`: marker, plain text.
  - `fragments/<path>`: the escaped body of each page, UTF-8, exactly the text `--out` puts between `<main>` and `</main>`. `<path>` is the output path (`README.md` gives `fragments/index.html`, `docs/X.md` gives `fragments/docs/X.html`).
  - `pages.json`: UTF-8 JSON, indented by two spaces, keys sorted, non-ASCII characters kept, one newline at the end. The same manifest and sources give the same bytes. Format version 1:

```json
{
  "pages": [
    {
      "approved_by": "operator",
      "approved_on": "2026-12-31",
      "fragment": "fragments/index.html",
      "fragment_sha256": "<sha256 of the fragment file>",
      "nav": 0,
      "path": "index.html",
      "sha256": "<released sha256 of the source>",
      "source": "README.md",
      "title": "Home"
    }
  ],
  "version": 1
}
```

  - `version`: 1. A renderer refuses any other value. A key is only added or changed together with a new version.
  - `pages`: the approved pages in manifest order. `nav` is the position in the navigation, from 0; the first page is the home link. `path` is the output path, `title` the manifest title as raw text (the renderer must escape it), `source`, `sha256`, `approved_on` and `approved_by` are the release record from the manifest, `fragment` the fragment file relative to DIR and `fragment_sha256` the SHA-256 of its bytes.
  - The fragments are already escaped and are inserted as they are. Everything else (head with CSP, navigation, footer) is the renderer's layout. A preview, its banners and `noindex` are not part of format 1.
- `tests/test_build_site.py` checks that rendering each staged fragment with today's layout gives the `--out` page byte for byte, and that the `--out` output of a fixture and of the repository manifest has the same tree hash as before this refactor (`ByteIdentityTest`; the repository hash is bound to the sha256 of `site/manifest.json` and is skipped once the manifest changes).

### `--check DIR`
- Builds nothing and never writes to or deletes from DIR. It is meant for an output that another tool produced (later Astro's `_site`).
- Exit 2: DIR is missing, not a directory or a symlink.
- Before any file is read, the tree is checked: a symlink anywhere, a file that is not a regular file (for example a FIFO) or a file type outside `ALLOWED_SUFFIXES` (and the marker `.borg-site` at the top) fails with exit 5, printed as `build_site: controls: PATH: ...`. So `.js`, `.json`, `.svg` and a stage directory fail.
- A DIR with no `.html` page fails with exit 4.
- Then, as in the build and in the same order: the public gate on every file in DIR, without allowlist (exit 1), `check_no_controls` (exit 5) and `check_site` (exit 4). The first stage with a finding decides. The marker `.borg-site` is allowed but not required.
- `--root` is not used: there are no sources to scan.

## Output
- `README.md` becomes `index.html`; any other `X.md` becomes `X.html` at the same path. Each page gets a navigation bar (manifest order), one shared `style.css` (light and dark mode, readable on a phone) and a footer with the project motto and the licence note (documentation CC-BY-SA-4.0 with attribution, software and data GPL-3.0-or-later, hardware CERN-OHL-S-2.0, see LICENSING.md).
- No scripts, no images, no external assets, no tracking. Each page sets a Content Security Policy that allows only the local stylesheet.

## No controls on the public site
Operator contract (#25, operator decision of 2026-12-31): the RX monitor, PTT, rig, rotor and node control stay on the tailnet only. The public site is read-only documentation. It must not contain anything that controls a station, and must not point to the private station network. `check_no_controls` in `tools/build_site.py` enforces this on every file in the output, for the normal build and for every `--include-pending` preview alike; a finding fails the build with exit 5. Like the other checks it is offline.

- File types: only the suffixes in `ALLOWED_SUFFIXES` (`.html`, `.css`, `.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.avif`; case does not matter) and the build marker `.borg-site` at the top of the output. Anything else fails, including `.js`, `.svg` (it can carry script), `.json` and files without a suffix. Symlinks fail. Image files are not text-scanned; their metadata goes through the public gate.
- Each `.html` and `.css` file and the marker are scanned twice: as written, and decoded with `html.unescape` and `urllib.parse.unquote`, repeated until the text no longer changes. All matching is case-insensitive. So `&#47;api&#47;`, `%2Fapi%2F`, `%252F...` and `<ScRiPt>` are caught. The rules are the constant `NO_CONTROL_RULES` plus `NO_CONTROL_NETWORKS`:
  - `script`: `<script` and `</script` in any case.
  - `event-handler`: an `on...=` attribute inside a tag.
  - `javascript-url`: `javascript:`, also with tabs or newlines inside the word.
  - `control-element`: `<form`, `<input`, `<button`, `<textarea`, `<select`, `<iframe`, `<object`, `<embed`.
  - `meta-refresh`: `<meta ... http-equiv="refresh"`. The Content Security Policy `<meta http-equiv>` is allowed.
  - `control-path`: the monitor and control paths `/radio`, `/tx`, `/rx` and `/api` as a root-absolute path (in `href`, `src`, `srcset`, CSS `url(...)` or plain text) or directly after a URL host (`https://host/api/...`). Relative site paths such as `docs/radio/x.html` or `../radio/x.html` do not match, so the site's own `docs/radio/` pages pass.
  - `tailnet-host`: any `.ts.net` name. `localhost`. `loopback`: `127.x.y` and `127.x.y.z`.
  - `private-address` (RFC 1918) and `cgnat-address` (RFC 6598 shared address space, the 100.64/10 block, used by tailnets): any dotted IPv4 address in these networks.
  - `websocket`: `ws://` and `wss://`.
- The decoded pass means markup that a page only shows as text (for example `&lt;form&gt;` in a code sample) fails as well. This is deliberate: fail closed. Such an example has to be described in words.
- Findings name the file, the line and the rule, never the matched text, so a tailnet name is not printed.
- Not covered: IPv4 addresses written as one decimal or hex number, IPv6 addresses (the public gate covers private IPv6), host names that resolve to the station network without being one of the forms above, and content inside images. This check does not replace the public gate or the human review.
- At the time of writing every page in `site/manifest.json` passes in a `--include-pending` preview with 0 findings, the preview banner included.

## Link and accessibility checks
After the gate passes, `check_site` parses every generated `.html` page with `html.parser` (no regular expressions on HTML) and checks it. Preview builds (`--include-pending`) run the same checks and fail the same way. Everything is offline (Stage A): no link is fetched and no network request is made.
- Internal links: every `href` of `<a>` and `<link>` that has no scheme is resolved relative to its page. It must name a generated file inside the output (a query, `..` out of the site, or a missing file is a finding). A `#fragment` must match an `id` on the target page; a fragment on a file that is not a page (for example `style.css#x`) is a finding.
- External links: only `https:` with a host is allowed. They are never fetched, so a dead external link is not found. `http:`, protocol-relative `//host` and every other scheme are findings. The converter keeps `http://` links, so an `http://` link in a source fails the build; `mailto:`, `javascript:` and other schemes already become plain text in the converter and leave nothing to check.
- Accessibility, a basic offline subset: `<html>` has a `lang` attribute (a BCP 47 shaped token, `en` for every page today); exactly one `<title>` with text; exactly one `<h1>`; no skipped heading levels (each heading is at most one level below the one before it, and the first one is `<h1>`, so h2 straight to h4 fails); every table has a header row (a row of `<th>` cells in `<thead>`, at least one with text); every link has text; no `id` occurs twice on a page.
- No alt text check: images are never embedded (see below), so there is no `<img>` to check.
- Headings map one to one: `#` becomes `<h1>`, `##` `<h2>` and so on. The generator does not renumber them, so a source with a skipped level or a second `#` heading fails until the Markdown is fixed. At the time of writing every page in `site/manifest.json` passes in a `--include-pending` preview.
- Not checked: colour contrast, keyboard order, reading level, the wording of link text and anything that needs a browser or a person. These checks do not replace a human review.

## Markdown subset
Headings (with anchor ids), paragraphs, nested bullet and numbered lists, tables with alignment, fenced and inline code, bold, italic, strikethrough, block quotes, rules and links.
- All text from the source is HTML-escaped. Raw HTML shows as text. HTML comments (the SPDX headers) are dropped.
- Links: `#anchor` and `http(s)://` links stay. A relative link to a page of the same build is rewritten to its `.html` page (with its fragment). Every other link (other repository files, pending pages in a normal build, `mailto:`, `javascript:` and other schemes) becomes plain text.
- Images are never embedded; only their alt text is shown. Photos need the separate review of #25 section 5.

## Not covered here
Astro (planned in [ADR-0020](adr/0020-astro-site.md): Astro renders only the layout, `build_site.py` stays the gate; the Astro project, `--stage` and `--check` exist, and CI and `pages.yml` build with it), DE/EN pages, journal, device profiles, GitHub status snapshot, an online check of external links, a full accessibility review, the editorial workflow, the release of the final build tied to its commit or artifact and the Pages deploy path (#25 sections 2, 3, 4 and 6) are still open. The gate does not replace the human privacy and rights review.

## Astro build (ADR-0020 step 4, local only)
`site/astro/` holds the Astro project. The CI job `site-astro` builds it on every push and pull request (step 6, below), and `pages.yml` publishes its output (step 7, below).
- **Pinning:** `astro` 7.5.5 exact, the only dependency. `package-lock.json` is committed, and `.node-version` is 22.24.0, which satisfies the `engines` field of Astro 7.5.5 (`node >=22.23.4`).
- **What Astro reads:** only the staging directory of `build_site.py --stage`, through `BORG_STAGE`. It refuses a `pages.json` other than version 1, a fragment path outside `fragments/` and a fragment whose SHA-256 differs from `pages.json`.
- **Layout:** `src/layouts/Page.astro` is the non-preview layout of `render_page`, with the same texts and the same escaping as `html.escape`. `public/style.css` equals `build_site.CSS`; `tests/test_site_astro.py` checks both, together with the pinning and the config.
- **Config:** `output: "static"`, no integrations, `compressHTML: false`, `build.inlineStylesheets: "never"`, `build.format: "file"`, no prefetch, no dev toolbar.
- **Local build** (the host has no Node; operator approval 2027-01-02 for the official Node image in Podman, pinned by digest):

```sh
IMG=docker.io/library/node@sha256:3f85f6ebae3420802287ac84c5d8f12390b5b594d1348c23940151ea59a2e3e6   # node 22.24.0
python3 tools/build_site.py --stage STAGE
cd site/astro
podman run --rm --userns=keep-id -v "$PWD":/w:Z -w /w $IMG npm ci --ignore-scripts --no-audit --no-fund
podman run --rm --network=none --userns=keep-id -e ASTRO_TELEMETRY_DISABLED=1 -e BORG_STAGE=/stage \
  -v "$PWD":/w:Z -v STAGE:/stage:ro,Z -w /w $IMG node_modules/.bin/astro build
python3 ../../tools/build_site.py --check dist
```

- **Result on 2027-01-02:** Astro built the 9 released pages. They are the same bytes as `--out` except one line: Astro writes `<!DOCTYPE html>` where `render_page` writes `<!doctype html>`. HTML does not care about the case of the doctype. `--check dist` passes (gate, controls, links and accessibility).
- **Licence check of the lockfile (step 5):** `tests/test_npm_licences.py` runs `borg.npm_licences.check` on `package-lock.json`. Every package needs a `license`, and it must be one of the permissive licences in `ALLOWED` (MIT, ISC, BSD-2/3-Clause, Apache-2.0, 0BSD, BlueOak-1.0.0, CC0-1.0 …) or match a decision in `DECISIONS`. A decision covers one package-name pattern and one exact licence expression, with its reason. Today there are two groups:
  - sharp/libvips under LGPL-3.0-or-later: optional, and the site uses no image pipeline.
  - lightningcss under MPL-2.0: a build-time CSS tool, not modified or redistributed.

  A changed licence or a new package outside the list fails the test, and so does a decision that no package needs any more. The lockfile field is npm metadata, a hint and not a verified licence (ADR-0005).
- **CI build (step 6):** the job `site-astro` in `.github/workflows/ci.yml` runs on `ubuntu-24.04`:
  - it stages the released pages, then runs `npm ci --ignore-scripts` in the Node image above (pinned by digest, the only step with network);
  - it runs `astro build` in `docker run --network=none` with telemetry off and the stage mounted read-only;
  - it runs `build_site.py --check site/astro/dist`;
  - it compares the result with the Python build using `diff -r`. Only the doctype line may differ, and the marker file `.borg-site` is left out.

  The job deploys nothing. Its token can only read, because the workflow has `permissions: contents: read`. `tests/test_site_astro.py` (`CiJob`) checks the digest against this page, the order of the steps, the build without network and that the job does not deploy.
- **Published build (step 7):** the build job of `pages.yml` runs the same steps as `site-astro`:
  - the gate first;
  - then stage, `npm ci --ignore-scripts`, `astro build` without network and `--check`;
  - then a `diff -r` against `--out`, allowing only the case of the doctype;
  - then the upload of `site/astro/dist`.

  A failing step means no upload, so the live site stays as it was. The deploy job and its rights are unchanged. The Python renderer stays the compared rollback (step 9). `withastro-astro` is `integrated` in the registry: the first Pages run with Astro (2027-01-02) built and deployed, and the live index starts with `<!DOCTYPE html>`.
- **Open:** the update plan (step 8), and removing or keeping the Python renderer (step 9).
