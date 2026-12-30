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

## Limits
- The band covers the coupler directivity only. The power uncertainty of the calibration (#191 target ±10 %) is not modelled; the calibration record has no field for it yet, so `valid` means "within the directivity tolerance", not "within the full error budget".
- The calibrated range is `p_min_w` ≤ P < `p_max_w` in both functions; a reading at `p_max_w` may already be clipping.
- One calibrated range for both detectors; a separate reverse range is not modelled yet.

## Not included
Hardware, detector curves, calibration procedure, the sweep source and switching path, Command Deck view (#49), any PTT inhibit (only under #5/#17, fail-inactive). The AD7606 samples conditioned detector voltages, not RF (#144 reservation for #191).
