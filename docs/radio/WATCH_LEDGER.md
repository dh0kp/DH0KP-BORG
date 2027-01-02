# Watch ledger (`borg.station.watch`, #252)

This module tracks what one receiver observed, when, and how sure that is. It only computes: it reads no device, writes no file and sends nothing. Its results are stage A simulation, not a bench measurement.

## Inputs
- **`Span(freq_mhz, start, end, tuning)`:** the receiver was on this frequency for this time. `tuning` says how that is known:
  - `fixed`: a fixed-frequency watch set by the operator, for example DB0SE on 438.950 MHz;
  - `verified`: a channel report read back from the radio during a scan;
  - `unverified`: for example the last stored memory, or a scan without a channel report.
- **One frequency at a time:** one receiver hears one frequency at a time, so overlapping spans are refused.
- **`Activity(start, end, freq_mhz=None)`:** a signal was heard, such as squelch open, a decode or an audio event from #20. The frequency is optional and never counts as proof.
- **`Gap(start, end, reason)`:** time without observation, for example a clone read (`clone`), a restart or a dropped link. The reason is required, and a gap cuts through every span.
- **Times:** all times are timezone-aware. Naive times, end before start, unknown tuning and frequencies that are not positive finite numbers are refused. At most 100,000 records are accepted.

## Report `ledger(window_start, window_end, spans, activity, gaps)`
The report has the format `borg.station.watch-ledger`, version 1:
- **`channels`:** one entry per frequency with a `fixed` or `verified` span. Each gives observed, active and silent seconds, the number of bursts, and the first and last activity.
- **`unobserved_s`:** window time with no span at all, gaps included, and the `gaps` themselves with their reason. This is where clone times show up as measurement gaps.
- **`unverified_tuning_s`:** time the receiver was on, but without a known channel.
- **`unassigned`:** the part of each activity that is not on a usable span, that is no span, an `unverified` span, a stated frequency that is not the span's (with 500 Hz tolerance), or a gap. A burst that is only partly on a channel is split: the channel gets the overlapping part, the rest is booked here. It is counted, never dropped, and never given to a channel. So the last memory state never becomes a current scan hit, and a frequency alone never decides the channel.
- **Counting:** time is counted as a union. Overlapping reports of one signal, such as squelch and a decode from #20, are counted once, so active time never exceeds observed time and the hourly ratio never exceeds 1. A burst is a group of events that overlap or touch in time. It counts once per channel it reaches, also when a gap or a span boundary cuts it, and once in `unassigned` if any part of it is unassigned.
- **`hourly`:** per channel and UTC hour, observed and active seconds and their ratio.
  - An hour without observation has ratio `None`: unobserved is not silent.
  - A burst across a channel change counts on both channels, each for the time it overlaps.
  - An instant decode (start = end) counts as a burst of 0 s.

## Limits
- Activity is not classified here. Noise, speech, CW identification and tones come from #20.
- No repeater is identified here. A frequency is not an identification, see `borg.ear.ident`.
- Priority channels, a manual pause and resuming a scan are plain spans and gaps here. There is no scan control and no device command.
- Tested with synthetic data only. Whether a real channel report from the UV-5R during a scan is reliable is open, because the bench test window of #252 has not run yet.

Local alerts on top of this report: [LOCAL_ALERTS.md](LOCAL_ALERTS.md).
