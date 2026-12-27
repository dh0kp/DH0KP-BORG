# Hardware pool: requests, allocation, return (#144)

The register is [`hardware/pool.json`](../hardware/pool.json), checked by `python3 tools/check_pool.py`. Issue #144 is the only way in. This page describes how an entry changes. It releases nothing: flashing, GPIO, RF, mains and productive equipment still need their own release.

## States of a unit
`ordered` → `arrived-unverified` → `qualified` → `reserved` / `in-use` → `returned` (back to the pool), `consumed` or `defective`.

- **Ordered** material can be planned, not used.
- **Arrived-unverified** units are not free: they need board or part QA first. `check_pool.py` never counts them as free.
- **Free** means `qualified` or `returned` with no holder.

## 1. Request (requesting lane, in #144)
One comment per request with:
- repo and issue (`owner/repo#n`);
- material id and quantity;
- purpose and time span;
- alternatives checked;
- return or consumption;
- test and release status.

A request is not a reservation.

## 2. Check and allocation (BORG lane)
- **Check:** the BORG lane checks the stock in the register and compares the request with all other open requests and claims.
- **No conflict:**
  - A **provisional** claim (`provisional: true`, with `until`) on units that are still ordered.
  - A **firm** claim on arrived units that are qualified, or accepted by the requester as unqualified. The units then move to `reserved` or `in-use`.
  - The change goes in a PR with `check_pool.py` passing and the independent review. The lane answers in #144 with the PR number. The claim counts only after the merge.
- **Conflict:**
  - A conflict is more wanted units than the quantity, or competing priorities. Example: two ESP32-S3 boards for three candidates.
  - Nothing is allocated. The lane writes the competing requests side by side in #144 and asks the operator one question. Only the operator decides priority.
- **Rules the check enforces:**
  - With a known quantity, all claims together never exceed it. With `quantity: "unknown"` this sum cannot be checked, so no claim on such a lot is made without counting the stock first.
  - Firm claims hold exactly the units that are reserved or in use.
  - Provisional claims only use units that are `ordered` or `arrived-unverified`, so they survive the arrival and must become firm after QA.

## 3. Arrival
When a delivery is confirmed by the operator or with a receiving note:
- the units move from `ordered` to `arrived-unverified`;
- provisional claims stay provisional until QA, then become firm.

A partial delivery splits the counts. Example: 1 `arrived-unverified`, 1 `ordered`.

## 4. Return, consumption, defect
- **Return:** the holder reports in #144 and the claim is removed. The units move to `returned` (free again) only if they come back as they went out. Boards that were flashed, used in a hardware-in-the-loop setup or wired differently go to `arrived-unverified` and need QA again before they count as free.
- **Consumption or defect:** the units move to `consumed` or `defective`, with a short reason in `notes`.

An expired `until` is not removed silently: the lane asks the holder.

## 5. Corrections
Every change is a PR. The PR names:
- the source (operator comment, receiving note, request);
- the time (`updated`);
- the issue.

The Git history is the audit trail. No MAC address, serial number, device path, private location or key goes into the register: the check refuses the obvious forms, and the rest is the author's duty.

## Classification (ADR-0016)
All of this is operator contract (#144 C), not a legal requirement. The work is stage A. Physical use of a unit follows its own stage and release.
