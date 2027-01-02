# Simulated selective write of a K1 clone image (#252)

`borg.radio_write_plan.plan(old, new, allow=None)` computes how a selective write from the radio's current image (`old`) to an edited copy (`new`) would look. It only computes. BORG contains no code that carries out such a plan, and no device, serial port or file is touched. Stage A.

## What the plan holds
- **`blocks`:** the 16-byte blocks (`radio_clone.WRITE_SIZE`) that differ, by radio address, with the bytes to send (`write`) and the old bytes (`restore`).
- **`backup`:** the sha256 of `old`. A real write would need a fresh read of the radio with exactly this hash right before writing, and that image is kept as the restore source.
- **`readback`:** the blocks to read after writing and the bytes expected there.
- **`restore`:** the same blocks with the old bytes, as the way back.
- **`release_required: true`, `simulation: true`:** writing needs its own release step (#252 body, #5/#17). No such step exists yet.

`apply_simulated(old, plan)` gives the image the radio would hold afterwards. It checks the backup hash first and is meant for tests and review.

## What is refused
- **Changes outside CHIRP's upload windows** (`radio_clone.UPLOAD_MAIN`, radio 0x0000–0x0CEF, 0x0D00–0x0DEF, 0x0E00–0x17FF). That covers the whole aux block (settings, band limits, firmware version) and the gaps 0x0CF0–0x0CFF and 0x0DF0–0x0DFF, which CHIRP never writes. So no calibration, band limit or firmware change can enter a plan.
- **Changes outside `allow`:** a narrower list of radio address ranges [start, end) on 16-byte bounds, for example only the channel memory.
- **Images of two radios:** a different ident or firmware field.
- **Identical images and files that are no UV-5R raw image** (`radio_image.check_image`).

## Limits
- The edited image comes from elsewhere, for example a copy edited in CHIRP. This module does not encode channels.
- It says nothing about whether a block is volatile or a stored start value. That needs the one-setting-at-a-time bench comparisons of #252.
- A plan is one pass over the difference, not a scan loop: BORG does not scan by writing the EEPROM.
