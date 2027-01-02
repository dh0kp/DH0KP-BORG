# FM voice from RSSI on a filter slope, offline (#358)

**Stage A (ADR-0016) only.** This is a simulator and an offline evaluation chain. No radio, serial port or USB device is touched, and nothing is transmitted. A result from the simulator says only that the chain works on its own model. It is no evidence that an SX1262 (Heltec V3) can receive speech this way. That needs the bench experiments of #358.

## Idea
The SX1262 is in continuous GFSK receive, with the FM carrier placed on one flank of its receive filter. Frequency deviation moves the carrier along the flank, so the instantaneous RSSI (`GetRssiInst`, 0x15, RSSI = −raw/2 dBm in 0.5 dB steps) follows the audio. The ESP32 samples RSSI with timestamps and sends it in blocks to the Pi, which evaluates it offline.

## Raw format `borg.rssi-capture` v1
A text file with one sample per line:

```
# borg.rssi-capture 1
# offset_hz=-5000          optional metadata, '# key=value'
<t_us> <raw>               integer microseconds, strictly increasing; GetRssiInst byte 0..255
```

The reader is strict. A wrong header, a bad line, a raw value outside 0..255, timestamps that do not increase or fewer than two samples refuse the whole file. The future bench firmware should write exactly this format, so the same tool reads simulated and recorded data.

## Chain (`borg.ear.rssi_slope.demodulate`)
1. raw → dBm (−raw/2).
2. Linear interpolation over the timestamps onto a uniform grid at the output rate (default 8 kHz). A gap longer than 5 ms is filled with the mean of the whole capture and counted (`filled_samples`).
3. Remove the DC level, then the speech band: second-order high-pass at 300 Hz and low-pass at 3000 Hz, each applied twice.
4. Optional first-order de-emphasis (`--deemphasis-us`).
5. `--invert` for the upper flank. There a rising frequency lowers the RSSI, so the polarity is flipped.
6. `to_wav8`: 8-bit unsigned PCM mono, normalised to the peak. This is the target format of #358. The effective resolution has to be judged separately.

The report gives the measured sample rate (from the mean interval), the jitter (standard deviation of the interval), the number of gaps (intervals over 1.5 times the median) and the longest gap. Equal RSSI values on their own do not show whether a sample is stale (#358).

## Checks
- `tone_snr_db`: the Goertzel power at the test tone over the median of 24 reference bins in 300..3000 Hz. The bins near the tone and its second harmonic are left out, and so are the first 50 ms while the filters settle.
- `sweep_flank`: from the mean RSSI of an unmodulated carrier per tuning offset (experiment 2 of #358). It returns the peak, the measured −3 dB width and the steepest point of each flank in dB/kHz.

## Simulator (`simulate`)
- **Model filter:** a fourth-order Butterworth magnitude, −3 dB at ±bw/2 (default 11.7 kHz).
- **Carrier:** offset from the filter centre, modulated by a sine or by given audio with a peak deviation (default 2.5 kHz). Without modulation it is a plain carrier.
- **Impairments:** Gaussian noise in dB, Gaussian jitter of the sample clock and a share of lost samples.
- **Output:** quantised to 0.5 dB like `GetRssiInst`, and deterministic for a given seed.

What the simulator shows on its model, with the test values (12 kS/s, 11.7 kHz, 1 kHz tone):
- On either flank (offset ±5 kHz) the tone stands more than 30 dB above the reference bins.
- In the flat middle of the filter the tone is more than 20 dB weaker.
- Without modulation there is no 1 kHz peak.
- With 5 % lost samples and 10 µs of jitter the tone still stands more than 25 dB above the reference.

A real filter is not a Butterworth filter, and a real RSSI detector has its own time constant and bandwidth. Experiments 1 and 2 of #358 measure exactly these.

## CLI
```
python3 tools/rssi_slope.py simulate OUT.txt --offset-hz -5000 [--tone-hz 1000 | --carrier] [options] [--force]
python3 tools/rssi_slope.py demod CAPTURE.txt [--wav OUT.wav] [--tone-hz 1000] [--deemphasis-us 750] [--invert] [--force]
python3 tools/rssi_slope.py sweep CAPTURE.txt ...      (each with '# offset_hz=...')
```
- **Files only:** the tool works on files alone and refuses paths under `/dev`, `/proc` and `/sys`.
- **Output files:** an existing file is replaced only with `--force`.
- **Output:** JSON on stdout. A capture written by `simulate` carries `# source=simulation`, and `demod` reports it.

## Not covered, and what the bench needs
- ESP32 firmware that samples `GetRssiInst` and sends blocks to the Pi. It would follow the generalised flashing release, backing up the current firmware first as #358 asks.
- Assigning the connected Heltec needs a USB allocation for the lane (stage B).
- A carrier or test tone from the operator's Baofeng (experiments 2, 3 and 5) is a transmission. It needs a TX release and an operator; the lane never triggers one.
- The digit test (at least 8 of 10 digits per run) needs real recordings and independent listening. Voice recordings and firmware backups do not go into the public repository.
