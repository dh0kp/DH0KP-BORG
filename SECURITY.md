# Security and safe operation

Do not publish credentials, private station locations, network inventories or live control URLs. Report suspected security flaws privately to the maintainer using GitHub's private vulnerability reporting if enabled; otherwise request a private contact without disclosing exploit details in public issues.

A transmitter must default to inhibited after boot/reset, require explicit local authorization, use a local timeout and release PTT on link failure. Rotor drives require hardware direction interlocks, preserved limits and local stop. No direct mains hookup to development boards. Mains, high-voltage tube radios, inductive loads and RF power require a suitable enclosure, isolation, protection and competent inspection. Test RF at a suitable dummy load with verified filtering, power and spectral performance. No unapproved hardware activation in CI.
