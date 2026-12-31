# BORG RF METER — measurement math (#191)

Stage A, hardware-free. `borg.rfmeter.metrics` turns calibrated forward and reverse power into SWR and power values with an explicit status. Nothing here is a measurement, a calibration or an acceptance value; the tolerances are the targets proposed in #191, not measured results.

## Inputs
- `p_fwd_w`, `p_rev_w`: power in watts from **calibrated** detectors. Raw detector voltages or their ratios are not accepted as power.
- `freq_hz`: the frequency, from a proven source or marked manual by the caller.
- `cal`: one calibration record with `id`, `valid_until` (YYYY-MM-DD), `f_min_hz`/`f_max_hz`, `p_min_w`/`p_max_w`, `directivity_db` and `floor_w` (detection floor). Unknown or missing fields make it invalid.
- `saturated` (required): the detector's saturation state. Only exactly `False` means not saturated; `True`, `None` (unknown) or anything else gives `invalid`, so an unconnected saturation signal can never let a clipped reading through.

## Results
| status | when | what is given |
|---|---|---|
| `invalid` | no or bad calibration, expired, frequency or forward power outside the calibration, forward power at the floor, saturation, reverse above forward, missing or non-finite values | reasons only, no numbers |
| `uncertain` | the upper band edge reaches the SWR cap of 99 (then 99 is only a lower bound), one side of the directivity band is further than 0.15 SWR from the point value, or the reverse power is at the floor or below `p_min_w` (one calibrated range for both detectors; a separate reverse range is not modelled yet) | `vswr_range` and `gamma_range`, `p_fwd_w`; `p_rev_w` and `p_net_w` only while the reverse reading lies inside the calibration (else `None`); no point value of Γ, VSWR or return loss |
| `valid` | both sides of the band are within ±0.15 SWR of the point value | `gamma`, `vswr`, `return_loss_db`, `mismatch_loss_db`, `p_net_w`, plus the band |

Formulas: |Γ| = √(P_rev/P_fwd), VSWR = (1+|Γ|)/(1−|Γ|), return loss = −20·log₁₀|Γ|, net power = P_fwd − P_rev, mismatch loss = −10·log₁₀(1−|Γ|²). The directivity D bounds the true |Γ| to measured ± 10^(−D/20). A reverse reading at the floor gives only an upper bound, so **SWR 1.0 is never reported as a reading**, only as the lower end of a band.

`envelope(samples, freq_hz=, cal=, today=, saturated=, qualified=)` gives peak, mean and minimum of calibrated forward-power envelope samples. It is `invalid` with a bad, expired or wrong-frequency calibration, saturation, or any sample at or above `p_max_w` (a sign of possible clipping). Clipping below `p_max_w` is not guessed from the shape, since a carrier is flat too: it must come from the detector's saturation state (required, only exactly `False` counts as not saturated), and `p_max_w` must lie below the detector's clipping point. Otherwise the result is at most `uncertain`: the peak is a PEP only once the detector bandwidth and sampling are proven with defined test envelopes (#191), which the caller states with `qualified=True` (only exactly `True`; strings such as `"False"`, `1` or other truthy values do not count). A peak resting on a single sample, or samples below `p_min_w` including those at the floor (counted as `below_cal`), also keep it `uncertain` (single sample: the second-highest sample is below half the peak). The mean assumes equally spaced samples.

## Calibration file

`borg.rf-calibration` v1 (`contracts/rf-calibration.v1.schema.json`, example `contracts/rf-calibration.v1.example.json`) holds one or more calibration records, one per frequency range, plus `device`, `created_on` and `evidence`. `evidence` names the issue, PR, comment or link of the bench measurement behind the values, or states plainly that there is none; the example's values are placeholders, not measurements.

`borg.rfmeter.calfile.load(path)` reads it fail-safe: a missing, unreadable, oversized (over 256 KiB), non-regular or symlinked file, invalid JSON (including `NaN`/`Infinity`), or any malformed record gives no records at all, so `measure()` and `envelope()` can only report `invalid`. Record ids must be unique. `select(calfile, freq_hz)` returns a record only when exactly one covers the frequency; outside every range, or where ranges overlap, it returns none with a reason. The loader checks form, never physical truth.

## Sweep analysis

`borg.rfmeter.sweep.analyse(points, thresholds=(1.5, 2.0))` evaluates a scalar sweep: `(freq_hz, result)` pairs, where each result comes from `measure()`. It reports:

- the **minimum**: the lowest point, refined by a parabola through it and its two neighbours;
- the **bandwidth** at each threshold: the contiguous region around the minimum where SWR is at most the threshold. Each edge is linearly interpolated between the points around the crossing.

The curve can be exported as CSV with `to_csv()`. Frequencies must strictly increase, and at least three points are needed.

Points that are not `valid` do not count as full values:
- An `invalid` point leaves a gap in the curve.
- An `uncertain` point contributes the upper end of its SWR band.

A result is `uncertain` in any of these cases:
- the minimum lies at a sweep edge, so the resonance may lie outside the sweep;
- a gap lies next to the minimum or at a band edge;
- a band reaches the sweep edge, so the value is a bound only;
- a band is narrower than three steps;
- the result rests on an uncertain point.

It is scalar only: no phase and no complex impedance. Synthetic sweeps are no acceptance value.

## Power ratings

`borg.rfmeter.rating` v1 (`contracts/rf-rating.v1.schema.json`, example `hardware/rfmeter/vhf-module.rating.example.json`) states how much power a meter module may carry. A document names the `module`, a `status` and a list of `entries`. Each entry covers one frequency range (`f_min_hz` < `f_max_hz`, both ends inclusive) and a set of `modes` (`CW`, `SSB`, `AM`, `FM`, `DATA`). It gives:

- `max_w`: continuous or average power limit;
- `max_pep_w` (optional): peak envelope power limit, at least `max_w`;
- `duty`: the highest on-time fraction `max` (0 < max ≤ 1) over `period_s`;
- `temp_c`: the rated ambient range `min` to `max` in °C;
- `derating` (optional): above `knee_c` the limit falls by `w_per_c` watts per °C. The PEP limit falls by the same factor.

Entries that overlap in frequency and share a mode are rejected, so a lookup never has to guess. `status` is `design` (design targets) or `measured`; `measured` needs an `evidence` string naming the bench measurement. The example is `design`: its values for 144–146 MHz in the 10 W class are targets, not measurements.

`borg.rfmeter.ratings.check(doc)` lists problems. `load(path)` reads a file fail-safe, like the calibration file: anything malformed gives no entries. `allowed(rating, freq_hz=, mode=, power_w=, pep_w=, duty=, temp_c=)` is deny-by-default. It returns `ok`, `reasons`, `limit_w` (the derated average limit, or `None`), `pep_limit_w` (the derated PEP limit, `max_pep_w` or else `max_w`, known under the same condition), `status` and `measured`. It denies in these cases:

- no valid rating;
- a frequency or mode without an entry;
- non-finite or negative inputs, or `pep_w` below `power_w`;
- a temperature outside the range;
- no temperature given;
- no duty cycle where `duty.max` is below 1;
- power, PEP or duty above the limit.

A missing temperature is always denied, with or without a derating. With a `design` rating, `ok` can be true, but `measured` is false and a reason says the rating is not measured. `measured` is true only for an allowed request against a `measured` rating. No result is a physical acceptance: the module checks form and arithmetic, not the hardware.

### Reading against the rating

`borg.rfmeter.rated.measure_rated(p_fwd_w, p_rev_w, freq_hz=, cal=, today=, saturated=, rating=None, mode=, temp_c=, duty=, env=, power_uncertainty=0.10)` is `measure()` with an optional rating check. Without `rating` it returns exactly what `measure()` returns. `check_rating(result, rating, freq_hz=, mode=, temp_c=, duty=, env=, power_uncertainty=0.10)` adds the same check to an existing `measure()` result and returns a copy. With a rating, the result gets four more keys:

- `rating`: the `allowed()` result for the measured forward power `p_fwd_w`, plus the checked `power_w` and `pep_w`, the `uncertainty` used and the upper bounds `power_upper_w` and `pep_upper_w`. With `env` (an `envelope()` result of the same transmission), its `pep_w` is checked as PEP.
- `rating_ok`: true only when `allowed()` says ok, every input was usable and `rating_margin` is `within`.
- `over_rating`: true when the forward power is above `limit_w` or the peak is above `pep_limit_w`.
- `rating_margin`: `within`, `uncertain` or `over`; `None` where no limit is known.

A reading is not exact. The calibration record has no field for the power uncertainty, so the check uses the constant `rated.POWER_UNCERTAINTY` = 0.10, the #191 target of ±10 % (a target, not a measured value), unless the caller passes `power_uncertainty`. The upper bound is reading × (1 + u). Forward power against `limit_w` and PEP against `pep_limit_w` are each judged, and the worse one counts:

| `rating_margin` | when | `rating_ok` | `over_rating` |
|---|---|---|---|
| `within` | the upper bound is at or below the limit | as `allowed()` says | false |
| `uncertain` | the reading is at or below the limit, but the upper bound is above it | false, with a reason | false |
| `over` | the reading itself is above the limit | false | true |

A reading exactly at the limit is therefore `uncertain` for any u > 0; with u = 0 the check is the plain comparison. With `uncertain` the `rating` block also says `ok` false and `measured` false. A `power_uncertainty` that is not a finite number with 0 ≤ u ≤ 1 (including `None` and booleans) is not replaced by the default: it fails closed, with a reason. The upper bounds are then `None`, every reading at or below the limit is `uncertain`, and a reading above it is still `over`.

The measurement's own `status`, `reasons` and values are never changed, so neither the rating nor the uncertainty can make a reading look more valid; read both. `rating_ok` is false in these cases:

- the measurement is `invalid`; the power is then not checked;
- `env` is invalid; the PEP is then not checked;
- `env` is `uncertain`; its peak is not yet a qualified PEP. A peak above the limit still sets `over_rating`, since undersampling can only hide a higher peak;
- `rating_margin` is `uncertain` or `over`;
- the power uncertainty is invalid;
- `allowed()` denies.

`over_rating` and `rating_margin` are set only where the limit is known. With an unknown frequency or mode, or without a temperature, the reading is denied (`rating_ok` false), not judged. With a `design` rating the block says `measured` false, with a reason. The rating's limits come from the rating document.

This is a measuring instrument. Nothing here keys, inhibits or controls a transmitter; `over_rating` and `rating_margin` are flags in a result, not an interlock. A PTT inhibit belongs to #5/#17 and is out of scope.

## Limits
- The band covers the coupler directivity only. The power uncertainty of the calibration (#191 target ±10 %) is not modelled in `measure()`; the calibration record has no field for it yet, so `valid` means "within the directivity tolerance", not "within the full error budget". Only the rating check uses it, as the constant described under "Reading against the rating".
- The calibrated range is `p_min_w` ≤ P < `p_max_w` in both functions; a reading at `p_max_w` may already be clipping.
- One calibrated range for both detectors; a separate reverse range is not modelled yet.

## Not included
Hardware, detector curves, calibration procedure, the sweep source and switching path, Command Deck view (#49), any PTT inhibit (only under #5/#17, fail-inactive). The AD7606 samples conditioned detector voltages, not RF (#144 reservation for #191).
