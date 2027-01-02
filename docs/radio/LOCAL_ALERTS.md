# Local alerts with duplicate filter (#252)

`borg.station.alerts.alerts(...)` turns callsign candidates and a watch ledger into local hints for the operator. Stage A: pure computation, synthetic data only.

## What it does
- **`rare_call`:** a `Sighting(at, call, confidence, freq_mhz=None)` whose reading has at least `min_confidence` (default 0.8) and that was seen fewer than `rare_below` times before (default 1, that is never). The count comes from the `history` that the caller passes and from earlier sightings in the same run. Readings below the confidence are counted in `low_confidence` and do not raise an alert.
- **`activity`:** a channel hour of the watch ledger ([WATCH_LEDGER.md](WATCH_LEDGER.md)) whose active share is at least `factor` times the channel's `baseline` share (default 3) and at least `min_ratio` (default 0.2). Only hours with at least `min_observed_s` of observation count (default 1800 s). An unobserved hour is not quiet, and a hardly observed one says nothing. A channel without a baseline gets no activity alert.
- **Duplicate filter:** an alert with the same kind and key (the callsign or the channel) less than `dedup_s` after the last kept alert of that key is suppressed (default 3600 s). The kept alert counts in `suppressed` how many it absorbed. Sightings are taken in time order, whatever the input order.

## Limits
- **Local hints only.** Nothing is sent, nothing is published, there is no network, push or e-mail path.
- **No logbook entry.** An alert does not write to #31 and does not create a QSO. A callsign stays a candidate until the operator checks it there, for example with `add-heard` and `confirm-swl`.
- **No audio.** The module holds no recording; retention and access of audio stay with #17.
- **Where the inputs come from** is the caller's job. The `history` and the `baseline` are not derived here, and the thresholds are starting values, not measured ones.
- **No bench evidence.** The test window of #252 is still open.
