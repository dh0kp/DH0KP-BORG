<!--
SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
SPDX-License-Identifier: CC-BY-SA-4.0
-->
# Static site build (#25)

Status: build tool only, ADR-0016 **Stage A** (development, no hardware, no RF). Nothing is published. There is no GitHub Pages workflow, no deploy step and no activation in this repository. Publishing needs an explicit operator GO (#25, sections 6 and Definition of Done 6). A successful build is not a release.

```sh
python3 tools/build_site.py --out DIR                    # approved pages only
python3 tools/build_site.py --out DIR --include-pending  # local preview only
python3 tools/build_site.py --hash SOURCE                # sha256 for a release record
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
Approval stays a human edit of `site/manifest.json`; no tool writes the manifest.
1. Review the source page as it will be published (for example with a `--include-pending` preview) and do the privacy and rights review of #25 section 5.
2. Run `python3 tools/build_site.py --hash SOURCE`, for example `--hash docs/ROADMAP.md`. It prints `<sha256>  SOURCE` (the `sha256sum` format) on stdout. It only reads: `SOURCE` must be listed in the manifest, and the manifest is parsed but not validated, so it also works while an entry is half edited.
3. In the entry, set `"release": "approved"` and add `"sha256"` (the printed value), `"approved_on"` (today's date) and `"approved_by"`.
4. Run `python3 tools/build_site.py --out DIR` and check it exits 0. Commit the source and the manifest entry together in a reviewed PR.
5. After any later change to the source, the normal build fails with exit 3 until the page is released again: repeat steps 1 to 4 with the new text. To withdraw a page instead, set it back to `"pending"` and remove the three release keys.

The hash only proves that the built text is the text that was approved. It is not a signature: anyone who can edit the manifest can also change the hash, so the release still depends on reviewing the PR that changes the manifest.

## Fail closed
- Exit 2: the manifest is missing, not valid JSON or not valid (unknown key, bad release value, absolute path, `..`, not `.md`, duplicate, missing source, a symlink out of the repository), or `--out` is a non-empty directory that is not an earlier build (marker file `.borg-site`). Such a directory is left untouched.
- The site is written to a staging directory next to `--out`. Then the public gate (`borg.publicgate`, docs/PUBLIC_GATE.md) scans every source page as raw text and every output file. Escaping turns quotes into `&quot;`, so the raw source is scanned as well. The repository allowlist is not applied: the build has no exceptions.
- Exit 1: any finding. The findings are printed masked, the staging directory is deleted and nothing is left at `--out`. An earlier build at `--out` is removed before the new build starts, so after a failure there is no stale site either.
- Exit 3: an approved source changed since its release (see above). The staging directory is deleted and nothing is left at `--out`.
- Each source is read once; the hash check, the page and the gate scan of the output all use those same bytes. The gate scans the source file once more as raw text.
- Exit 0: the staging directory is renamed to `--out`.

## Output
- `README.md` becomes `index.html`; any other `X.md` becomes `X.html` at the same path. Each page gets a navigation bar (manifest order), one shared `style.css` (light and dark mode, readable on a phone) and a footer with the project motto and the licence note (documentation CC-BY-SA-4.0 with attribution, software and data GPL-3.0-or-later, hardware CERN-OHL-S-2.0, see LICENSING.md).
- No scripts, no images, no external assets, no tracking. Each page sets a Content Security Policy that allows only the local stylesheet.

## Markdown subset
Headings (with anchor ids), paragraphs, nested bullet and numbered lists, tables with alignment, fenced and inline code, bold, italic, strikethrough, block quotes, rules and links.
- All text from the source is HTML-escaped. Raw HTML shows as text. HTML comments (the SPDX headers) are dropped.
- Links: `#anchor` and `http(s)://` links stay. A relative link to a page of the same build is rewritten to its `.html` page (with its fragment). Every other link (other repository files, pending pages in a normal build, `mailto:`, `javascript:` and other schemes) becomes plain text.
- Images are never embedded; only their alt text is shown. Photos need the separate review of #25 section 5.

## Not covered here
Astro, DE/EN pages, journal, device profiles, GitHub status snapshot, link check, accessibility checks, the editorial workflow, the release of the final build tied to its commit or artifact and the Pages deploy path (#25 sections 2, 3, 4 and 6) are still open. The gate does not replace the human privacy and rights review.
