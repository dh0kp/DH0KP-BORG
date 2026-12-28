# BORG RF METER — measurement math (#191)

Stage A, hardware-free. `borg.rfmeter.metrics` turns calibrated forward and reverse power into SWR and power values with an explicit status. Nothing here is a measurement, a calibration or an acceptance value; the tolerances are the targets proposed in #191, not measured results.

## Inputs
- `p_fwd_w`, `p_rev_w`: power in watts from **calibrated** detectors. Raw detector voltages or their ratios are not accepted as power.
- `freq_hz`: the frequency, from a proven source or marked manual by the caller.
- `cal`: one calibration record with `id`, `valid_until` (YYYY-MM-DD), `f_min_hz`/`f_max_hz`, `p_min_w`/`p_max_w`, `directivity_db` and `floor_w` (detection floor). Unknown or missing fields make it invalid.
- `saturated`: the detector reports saturation.

## Results
| status | when | what is given |
|---|---|---|
| `invalid` | no or bad calibration, expired, frequency or forward power outside the calibration, forward power at the floor, saturation, reverse above forward, missing or non-finite values | reasons only, no numbers |
| `uncertain` | the directivity band is wider than ±0.15 SWR, or the reverse power is at the floor | `vswr_range` (and `gamma_range`); no point value |
| `valid` | the band is within ±0.15 SWR | `gamma`, `vswr`, `return_loss_db`, `mismatch_loss_db`, `p_net_w`, plus the band |

Formulas: |Γ| = √(P_rev/P_fwd), VSWR = (1+|Γ|)/(1−|Γ|), return loss = −20·log₁₀|Γ|, net power = P_fwd − P_rev, mismatch loss = −10·log₁₀(1−|Γ|²). The directivity D bounds the true |Γ| to measured ± 10^(−D/20). A reverse reading at the floor gives only an upper bound, so **SWR 1.0 is never reported as a reading**, only as the lower end of a band.

`envelope(samples, floor_w)` gives PEP, mean and minimum of calibrated forward-power envelope samples. It is only as good as the detector bandwidth and sampling behind them, which #191 requires to be proven with defined test envelopes first.

## Not included
Hardware, detector curves, calibration procedure, sweep mode, Command Deck view (#49), any PTT inhibit (only under #5/#17, fail-inactive). The AD7606 samples conditioned detector voltages, not RF (#144 reservation for #191).
