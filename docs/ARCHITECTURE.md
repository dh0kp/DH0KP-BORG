# Architecture v0.1

```mermaid
flowchart TD
  U[Operator / UI] --> C[Core: Linux]
  C --> N[Node: ESP32]
  C --> I[IF: ADC/DAC + DSP/FPGA]
  N --> A[Audio + PTT adapter]
  N --> R[Rotor and station I/O]
  I --> H[RF conversion, filtering, band-specific PA]
  A --> X[Legacy transceiver]
  G[Local Guard] --> H
  G --> X
  G --> R
```

Core owns discovery, capability registry, policy, telemetry and session state. Nodes own time-critical actions with fail-safe defaults; audio, I/Q, command and telemetry channels must be logically distinct. Start with a versioned transport-independent capability schema. No mandatory cloud dependencies.

Modules: Core, Node, Audio, IF, Synth, Power, Guard, Rotor, Switch/Tuner, Spectrum/Lab, Tracker. ESP32 for control/audio transport, not direct wideband RF digitization. FPGA/fast converters evaluated only where required. Preserve analog IF/RF stages if compatible with mode/bandwidth; characterize gain, phase, dynamic range, stability and linearity.

Legacy interfaces: K1 audio/PTT on UV-5R++ (verify revision and electrical levels); TS-700G VOX connector and internal IF/VFO paths (verify model-specific service diagram and measurements); rotor initially via equivalent isolated contact control, with position returned by a suitable input. Waveshare Ethernet/PoE Modbus or programmable ESP32 relay boards are candidates, not validated motor switching designs.

Stage local simulation before hardware. Use safe local timeouts, TX inhibit, explicit operator authorization, motor interlocks and limit stops. HF 10 m first, 100 W only after band-specific PA/filter/thermal validation. 2 m/70 cm use appropriate RF chains. LoRa/LoRaWAN experiments remain separate from amateur traffic and follow applicable service rules. Power-quality measurement needs a properly isolated, rated measurement front end; no development board connected directly to mains.

ADRs and device dossiers document exact revisions, interface ratings, source links, measured evidence and known limitations.
