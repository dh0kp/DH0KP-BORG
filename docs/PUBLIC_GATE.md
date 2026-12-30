<!--
SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
SPDX-License-Identifier: CC-BY-SA-4.0
-->
# Public content and privacy gate (#25)

Status: software check, ADR-0016 **Stage A** (development, no hardware, no RF). It runs in CI before the tests and locally before every commit, push or PR.

```sh
python3 tools/public_gate.py            # every git-tracked file (git ls-files)
python3 tools/public_gate.py PATH ...   # only these files or directories
python3 tools/public_gate.py --json     # findings as JSON
```

Output is `path:line: rule` (line 0 = whole file). The matched text is masked: at most two leading characters are shown, never the full value. Exit 0: no findings. Exit 1: findings. Exit 2: the file list could not be built. The tool changes nothing. Logic: `src/borg/publicgate.py`; tests: `tests/test_public_gate.py`.

## Classification
- **Operator contract:** the repository is public (ADR-0002), so a finding blocks the change (#25 section 5, AGENTS.md: no credentials, station locations or private network details).
- **Voluntary quality standard:** the exact patterns, thresholds and the masking. They can become stricter in a reviewed PR.
- **Legal requirement:** none is interpreted here. Data protection and image rights still need a human check (see limits).

## Fail closed
Nothing is skipped silently. Each of these is a finding:
- `unreadable`: the file cannot be read (missing, directory, permission, over 20 MB), including files that git tracks but that are gone from the checkout.
- `binary-unreviewed`: content with a NUL byte or invalid UTF-8 that is not one of the image types below. It only passes through a reasoned allowlist entry.
- `image-broken`: an image file that cannot be parsed (bad signature, truncated segment or chunk, CRC error, missing end marker).
- `allowlist-invalid`, `allowlist-stale`: see below.

## Text rules
| Rule | Finds | Does not find |
|------|-------|---------------|
| `secret-private-key` | PEM private key headers (RSA, EC, OPENSSH, ENCRYPTED, PGP block) | public keys, certificates |
| `secret-token` | GitHub (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`, `github_pat_`), Slack `xox?-`, AWS access key IDs, Google API keys, each with full length | the bare prefix in prose |
| `secret-assignment` | `password`, `passwd`, `passphrase`, `psk`, `secret`, `token`, `api_key` (also with a prefix such as `wifi_` or `CONFIG_`) assigned a quoted literal with `=`, `:` or `:=`; outside code files also an unquoted `KEY=value` line | placeholders: empty, under 4 characters, `<...>`, `${...}`, `$VAR`, `{{ ... }}`, `%s`, `xxx`, `***`, `...`, `changeme`, `example`, `dummy`, `redacted` and similar; expressions in code |
| `wifi-psk` | `psk=`, `wpa_passphrase=`, `wpa_psk=`, `sae_password=`, NetworkManager `802-11-wireless-security.psk` lines | placeholders as above |
| `private-ipv4` | RFC 1918 (10/8, 172.16/12, 192.168/16), shared address space 100.64/10 (used by tailnets), link-local 169.254/16, with or without prefix length | loopback 127/8, `0.0.0.0`, documentation nets 192.0.2/24, 198.51.100/24, 203.0.113/24, public addresses |
| `private-ipv6` | unique local addresses (first byte `fd`) and link-local `fe80` /10, also with a zone index | `::1`, `::`, documentation prefix `2001:db8::/32`, public addresses |
| `tailnet-name` | host names under `ts.net` | the wildcard `*.ts.net` in prose |
| `mac-address` | exactly six two-digit hex groups with one separator, `:` or `-` | times, dates, longer colon runs, space-separated hex dumps, `0x` numbers, all-zero, all-ones, the RFC 7042 documentation block `00:00:5e:00:53:xx` |
| `serial-by-id` | `/dev/serial/by-id/` followed by a concrete device name | the bare directory, `<device>`, globs, `${VAR}` |
| `coordinates` | a pair of decimal numbers with at least four decimals each, latitude ≤ 90, longitude ≤ 180, at least one of them ≥ 1 in magnitude | fewer decimals, out-of-range pairs, lists of small numbers such as band edges |

To keep the tool itself clean, the private networks in `src/borg/publicgate.py` are built from integers, and the tests assemble every synthetic secret, address and name at run time.

## Image rules
`.jpg`, `.jpeg`, `.png`, `.webp`, `.gif`, `.tif`, `.tiff` are parsed, not trusted by extension:
- `metadata`: JPEG APP1 Exif or XMP (any APP1), APP13 IPTC, comment segment; PNG `eXIf` and every `tEXt`/`iTXt`/`zTXt` chunk (XMP is named in the detail); WebP `EXIF` and `XMP ` chunks; GIF comment, XMP and unknown application extensions; TIFF Exif, XMP, IPTC and GPS tags.
- `metadata-gps`: additionally, when the Exif data has a GPS IFD or the XMP names GPS fields.

Only cleaned derivatives from a controlled export belong in the repository (#25). The gate does not remove metadata; it refuses the file.

## Allowlist
Exceptions live only in `contracts/public-gate-allow.json`; there are no inline markers. The file is versioned and kept small (the test allows at most 30 entries).

```json
{"version": 1, "entries": [
  {"path": "tests/test_example.py", "rule": "private-ipv4", "match": "<exact matched text>",
   "reason": "Synthetic negative input: the parser must refuse a private address."}
]}
```

- `path`: exact repository path or a glob (`fnmatch`, `*` also crosses `/`).
- `rule`: one text, image or file rule from the tables above.
- `match` (optional, recommended): the exact matched text. Without it the entry covers every finding of that rule in the path.
- `reason` (required, at least 10 characters): why this is not private data, e.g. "synthetic negative test input" or "reviewed binary, no personal data". Name the review, not the content.
- An entry without a valid reason, with an unknown rule or key, or an unreadable file is `allowlist-invalid`. An entry that matches nothing is `allowlist-stale` (on a full scan always, on a partial scan when its path was scanned). Remove stale entries.
- The `match` values inside the allowlist file are not reported against the allowlist file itself.
- A real secret or real private detail is never allowlisted: remove it, and for a leaked secret rotate it as well (#25). Removing it from the tree does not remove it from the git history.

## Limits
- It does **not** replace the human visual and rights check of #25: displays, stickers, documents, number plates, serial plates, people, reflections, consent, authorship and licences in images stay a manual review.
- No person or face recognition, no OCR, no QR code decoding, no check of image content.
- Only the current tree, **not the git history**, not issues, PR texts, comments, CI logs or external uploads.
- Pattern based: a secret in an unusual format, a private host name without a known suffix, an SSID, a serial number or a call sign of a third party is not found. A clean run is not a release.
- Text in non-UTF-8 encodings counts as binary and needs a review entry.
