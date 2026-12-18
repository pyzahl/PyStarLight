# camera-test-clock: plan and decisions

Status 2026-12-12: design settled in discussion with the owner, **code later**. Nothing committed yet.
The files under `testclock/` are an earlier BCD prototype (see "Current files") and get rewritten.

## Goal

A GPS-disciplined LED clock that a camera films, plus a reader that gets each frame's **exposure start
and length** from the LEDs and compares them with the recording's time stamps: camera timing offset,
jitter, exposure, dropped frames. Any camera, any exposure from about 0.1 ms to 1 s.

Ground rules (owner): fewest LEDs, simplest form, **100 % no guesswork** in the analysis: no fits that can
pick a wrong solution, no reliance on LED brightness levels. Human-readable digits are not needed.

## Hardware

- **ESP32-D0WD-V3** (ESP32 WROOM, dual core 240 MHz, 40 MHz crystal) on `/dev/ttyUSB0` via CH340.
  Arduino ESP32 core **4.0.0** installed (`arduino-cli`, user in `dialout`); `esptool` present.
- **LED strip: APA102 / SK9822** (owner has it). Two wires, SPI-like (clock + data), not I2C.
  Each LED takes a 32-bit frame (`0xE0 | global5`, B, G, R); start frame 32 zero bits; end frame at least
  n/2 extra clocks (SK9822 also wants a 32-bit zero "reset" frame after the data). Data passes LED to LED:
  **LED i switches about (32 + 32 i) / f_SPI after the transfer starts** (1.6 us per LED at 20 MHz).
- **u-blox NEO-M8N GPS** (owner, "soon"): PPS (timepulse) + NMEA on UART. The RMC sentence after a PPS
  carries the UTC of that PPS. PyStarLight's `capture/gps_ublox.py` knows the module (UBX-CFG-TP5 etc.).
- Default pins (until the owner says otherwise): strip data GPIO 23, clock GPIO 18 (VSPI), PPS GPIO 4,
  GPS UART2 RX 16 / TX 17.

## The face (decided)

All LEDs only fully **on or off**, colour value 255 (no PWM on the 8-bit channel); dim only with the
SK9822 global current or a filter. One colour channel in use (mono cameras add R+G+B).

| part | code | LEDs | why |
|---|---|---|---|
| REF | always on | 1 | brightness scale per frame (per-LED gain from frames where an LED is fully on); finds the strip |
| seconds 0..59 | cyclic 6-bit Gray | 6 | changes once per exposure (< 1 s): one half-lit LED gives both values and the moment |
| 0.1 s decade | Johnson counter | 5 | 10 states with 5 LEDs, one LED changes per step |
| 0.01 s decade | Johnson | 5 | |
| 0.001 s decade | Johnson | 5 | |
| **minimum** | | **22** | |
| optional 0.1 ms decade | Johnson | +5 | only helps for exposures under ~1 ms |
| optional minutes 0..59 | cyclic Gray | +6 | camera stamps are right to seconds: only to check badly set cameras |
| optional hours | cyclic Gray, 24 h: 5 / 12 h: 4 | +5 / +4 | same |
| optional FIX | on with GPS fix + PPS lock | +1 | (or blank the face without a fix) |

Strip order: data input end first, **fastest decade first** (smallest delay), then slower ones, REF and
the slow Gray groups at the far end. Dark gap LEDs between groups if the LEDs would merge in the image.

### Johnson counter (5 LEDs, states 0..9)

```
0: ○○○○○   5: ●●●●●
1: ●○○○○   6: ○●●●●
2: ●●○○○   7: ○○●●●
3: ●●●○○   8: ○○○●●
4: ●●●●○   9: ○○○○●
```

LED i (0..4) is on for states i+1 .. i+5: a 50 % square wave, period 10 steps, each LED shifted one step.
Exactly one LED changes per step, including the wrap 9 -> 0. On a ring of 5 LEDs: an arc growing, then
shrinking.

### Cyclic Gray codes for 60 / 24 / 12 values

The reflected Gray code g(k) = k ^ (k >> 1) is not cyclic for 60 values (59 -> 0 changes 3 bits). Use the
middle codes of the 2^n code, which are cyclic because g(k) and g(2^n - 1 - k) differ only in the top bit:
- 60 values (seconds, minutes): value v -> g(v + 2), codes 2 .. 61 of 64 (6 bits)
- 24 values (hours): v -> g(v + 4), codes 4 .. 27 of 32 (5 bits)
- 12 values: v -> g(v + 2), codes 2 .. 13 of 16 (4 bits)

## Decoding (closed form, no search)

Per LED: share = (brightness - background) / (full-on brightness), full-on = REF x the LED's gain
(gain from frames where that LED is certainly on for the whole exposure). Shares are 0, 1, or partial.

**Johnson decade, step s, exposure T <= 5 s (half the decade's cycle):** every LED changes at most once in
the frame. A partial LED that went on: change time t_c = a + T - share x T; went off: t_c = a + share x T
(a = exposure start). The changes inside the frame are consecutive steps of the code, t_c = t_0 + j s, so
for each of the 10 possible start states the partial LEDs give a small **linear** system in (a, T)
(least squares with >= 2 partial LEDs); only the start state consistent with the 0/1 LEDs and with
"which LED rises / falls next" fits. With a single partial LED, T comes from another decade or the nominal
exposure. A frame with no partial LED: the state is read directly (exposure inside one step).
**T > 5 s:** an LED switches twice in the frame: skip the decade (nearly grey, ~0.5 each, see the
refinement note below); the next slower decade covers it. The decades are 10x apart, so every T from about
0.2 ms to 1 s lasts 2 .. 5 steps of one decade (and the slower decades read a plain state or one switch).

### What a Johnson counter is (as explained to the owner, 2026-12-12)

A shift register whose **inverted** last output feeds its input ("twisted ring" / "Moebius" counter, after
Robert R. Johnson; the CD4017 decade counter is one, with decoded outputs). From all off it fills with ones
one position per clock, then with zeros, and repeats: 5 stages = 10 states, exactly one stage changes per
step, every stage on for half the cycle. For the clock: each of the 5 LEDs is a square wave, on 5 steps and
off 5, each shifted one step from the next; at every step boundary exactly one LED switches, and which one
tells which boundary it was.

### Worked example (10 ms decade)

Exposure start a = 0.123 s, length T = 33 ms, end b = 0.156 s. At the start the decade is in state 2
(●●○○○); inside the exposure it steps three times: 0.130 s LED 2 on, 0.140 s LED 3 on, 0.150 s LED 4 on.
Measured shares (brightness / fully-on brightness):

| LED   | 0 | 1 | 2     | 3     | 4     |
|-------|---|---|-------|-------|-------|
| share | 1 | 1 | 0.788 | 0.485 | 0.182 |

Read back, no search:
1. LEDs 0-1 full, 2-4 partial: the exposure began in state 2, and LEDs 2, 3, 4 came on, in that order,
   10 ms apart.
2. An LED that came on at t_c has share = (b - t_c) / T, so neighbours differ by step / T:
   0.788 - 0.485 = 0.303 -> **T = 10 ms / 0.303 = 33.0 ms**.
3. When LED 2 came on comes from the slower 100 ms decade: it reads a plain 1 (no switch within 33 ms), so
   0.1 .. 0.2 s, and LED 2 comes on at 0.130 s.
4. **b = 0.130 + 0.788 x 0.033 = 0.156 s, a = b - T = 0.123 s.** The third LED is a check.

### When a decade measures directly

| switches of the decade inside the exposure | gives |
|---|---|
| 2 or more (exposure 2 .. 5 steps) | start and length, closed form as above |
| exactly 1 | the start, with the length from another decade or the camera setting |
| none (exposure inside one step) | the state only: use the next faster decade |
| an LED twice (more than 5 steps) | use the next slower decade |

### Precision (honest limit)

The error scales with the exposure: a share with 1 % noise is 1 % of T in time. Single frame: ~10 us at
1 ms, ~80 us at 8 ms, ~0.3 ms at 33 ms. Every integrating method has this limit (bars too). For a timing
test it is fine: the camera's offset is the same in every frame, so N frames improve it by sqrt(N)
(100 frames: 10x).

Refinement left out on purpose: decades faster than the exposure are not perfectly grey (the partial
cycles at the start and end tilt their shares by up to 5 steps / T), so a fit could add precision, but that
brings the search back. Not in the plan.

Combine decades coarse to fine: each gives a mod 10 s_k; the slower one fixes the integer part.

**Gray seconds (and minutes, hours):** at most one change in a sub-second exposure. All LEDs 0/1: read the
value. One partial LED: the two values on either side, and the change moment t_c = a + share x T (or the
mirror for a rising LED), which must agree with the decades (a check, not a guess).

Known per-LED switching delay ((32 + 32 i) / f_SPI + measured firmware latency) is subtracted from each
LED's change times.

## Firmware plan (ESP32, Arduino sketch, `firmware/testclock_esp32/`)

- **Core 1 does nothing but the face:** prebuilt SPI buffer, busy-wait on `esp_timer_get_time()` (1 us)
  until the next step minus the lead, then send the whole strip (22-38 LEDs: 35-60 us at 20 MHz, shorter
  than the 0.1 ms step: no partial updates needed). Next buffer computed right after. WiFi / BT off.
- **Lead:** start each transfer early by the fastest decade's LEDs' delay, so they switch on the step;
  slower decades switch a few us late (recorded, the decoder subtracts it).
- **PPS on core 0:** GPIO interrupt stores `esp_timer_get_time()`; a running estimate of local us per GPS
  second (crystal ppm, temperature); steps scheduled at pps_time + k x period / 10^n.
- **NMEA (UART2):** RMC status `A` and the UTC of the PPS just before; the next PPS = that + 1 s. Lock
  needs a PPS within 1.5 s and a valid RMC; otherwise FIX off (or face blank except REF).
- **Demo mode before the GPS arrives:** time set over USB serial (`T hh:mm:ss`, `D yyyy-mm-dd`), free
  running on the ESP32 crystal, FIX off. Serial status line: lock, PPS jitter, period, last RMC.
- Strip type switch (APA102 / SK9822 end frame), SPI clock, global brightness, pins: `#define`s at the top.
- Check on the bench with a scope or photodiode: PPS vs an LED of the fastest decade (latency, jitter).

## Analysis tool plan (`testclock/`)

- `face.py`: the face as code (LED order, codes, delays): the single source; the firmware mirrors it.
- `decode.py`: the closed-form decoder above.
- `measure.py`: recording (via `pystarlight.open_movie`) + LED positions (pixel of the first and last LED,
  linear along the strip, or a positions JSON) -> per frame: brightness per LED (aperture minus local
  background), shares, decoded start / length, the frame's stamp (put on the same footing via
  `pystarlight.station` time reference: start / middle of exposure), offset; summary: median offset,
  jitter, exposure measured vs nominal, frames with a missing step (drops). CSV + a plot.
  Rolling shutter: the clock's image rows set when it was exposed; report its rows (and correct with the
  camera's line time where known, e.g. CAPTURE.md's VEYE IMX178 14.33 us).
- `simulate.py`: synthetic frames from face + window + noise, for the tests.
- Tests in `camera-test-clock/tests/` (not in PyStarLight's `testpaths`; run
  `uv run --group test pytest camera-test-clock/tests`).

## Considered and set aside

- **BCD digits** (52 LEDs for HH:MM:SS.ssss): digits faster than the exposure blend into a fixed grey
  pattern (bit shares 0.5 / 0.4 / 0.4 / 0.2), the digit near the exposure length into ambiguous mixtures;
  needs a global fit (prototype: seconds per frame, wrong slots at ~200 ms). Rejected.
- **10-LED running-light bars / one-hot rings** (e.g. the owner's race clock dots, 60-96 positions):
  robust and readable, but 10 LEDs per decade where Johnson needs 5.
- **Brightness blending** (moving dot crossfading over 3-5 LEDs, sine / cosine quadrature pairs, comet
  tails): elegant and self-calibrating (sum constant), but the 8-bit brightness is PWM (APA102 ~19 kHz,
  SK9822 ~4.7 kHz, WS2812 ~0.4-1 kHz: values to verify), so short exposures catch random PWM phases;
  8-bit steps. Not "no guesswork". Could come back as a refinement for exposures > ~1 ms.
- **Colour multiplexing** (two dots in two colours on the same LEDs, as in the owner's race clock):
  occultation cameras are mostly mono and add the channels.
- **WS2812**: slow data (~30 us per LED), no partial updates, slow PWM.
- **Pico + 74HC595 shift registers** (first sketch): global latch is nice, but the owner's hardware is
  the ESP32 + APA102 strip.

Reference: the owner's race timer / clock, github pyzahl/race-timer-counter-clock, `RunRTCClock` in
`Core/Src/op_modes.c` (STM32, WS2812 7-segment HH:MM, 96-LED ring of the last digit with a blue
seconds dot and a green 1-turn-per-second dot with a comet tail, redrawn every 50 ms).

## Open questions for the owner

- Exact strip (APA102 or SK9822), LED pitch, how many LEDs available; ring or straight piece.
- Pins as wired.
- Minutes / hours (+11 LEDs) or seconds only; 0.1 ms decade (+5); FIX LED.
- How the camera sees the clock (distance, lens / telescope, defocus): sets gaps between LED groups.

## Current files (2026-12-12)

- `testclock/face.py`, `testclock/decode.py`: the **BCD prototype** (52 LEDs, staged fit; works to
  10-50 us for exposures <= 8 ms, misses at ~200 ms, ~4 s per frame). To be replaced by the design above.
- `tests/`, `hardware/`, `firmware/testclock_esp32/`: empty.
- Scratch simulations (not kept): `/tmp/claude-1000/s/652401454005/scratchpad/ds_*`, `bcd_try.py`.
