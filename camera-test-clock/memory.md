# camera-test-clock: plan and decisions

Reference for users (layout, blocks, special LEDs, GPS lock, commands): `README.md`.

Status 2026-12-22: **firmware V0.0** runs on the owner's ESP32 with both SK9822 strips attached and lit
(demo mode, no GPS yet): two 22-LED strips, see "Two strips" and "Firmware V0.0". Compile + upload:
`firmware/flash.sh` (`-c` compile only, `-m` serial monitor after, `-p PORT`). The clock starts at
2026-01-01 on every boot: set it with `U <unix>` until GPS, or by NTP: with
`firmware/testclock_esp32/secrets.h` (git-ignored; template `secrets_example.h`: WIFI_SSID, WIFI_PASS,
optional NTP_SERVER; HOME_SSID / HOME_PASS taken too) the io task (core 0) connects at boot while the
face task waits paused (one all-off frame, then NO SPI traffic: LEDs dark, strips' clocks quiet), takes
one SNTP time (a few ms; then the router as a second server), then WiFi off + esp_wifi_deinit (owner:
WiFi only for the clock setting, then all off). A restart after the sync (tried 2026-12-24) kept the
system time but lost the boot: the clock ran 251 ms late (camera test 2): removed. Serial `N` repeats
it; skipped under GPS lock. On failure it says why (status, scan: is the network seen at 2.4 GHz).
Status line: time source (boot / serial / ntp / gps) and CPU MHz. WiFi build: 78 % of flash.
Works on the owner's network (2026-12-24, -80 dBm). Lessons on the way:
- `sntp_get_sync_status()` returns COMPLETED once, then RESET: test the system time instead (set to 0
  before the request).
- Starting WiFi while the face ran gave steps up to 3 ms late: the face pauses now.
- The SPI start once took 27-45 us instead of 10 (constant, any time, even with WiFi never started): the
  code layout in the flash cache. face_task / face / pack / to_utc / to_local / get_model are IRAM_ATTR
  now -> 10-11 us again. Watch `spi start` in the status after any firmware change. The analysis tool is not
written; the files under `testclock/` are an earlier BCD prototype (see "Current files") and get rewritten.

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
- Pins in V0.0 (until the owner says otherwise): fast strip clock 18 / data 23 (VSPI), slow strip
  clock 14 / data 13 (HSPI), PPS GPIO 4, GPS UART2 RX 16 / TX 17, marker GPIO 2 (on-board LED).

## The face (decided 2026-12-12; the LED order is now the two strips below)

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
LED 4..0   (highest left)
0: ○○○○○   5: ●●●●●
1: ○○○○●   6: ●●●●○
2: ○○○●●   7: ●●●○○
3: ○○●●●   8: ●●○○○
4: ○●●●●   9: ●○○○○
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

## Two strips (decided 2026-12-18; 22 LEDs each since 2026-12-22, owner's SK9822 tape)

LED 0 = data input end. `FAST_LEDS` / `SLOW_LEDS` 22: LEDs the layout leaves over are sent dark.
`FAST_GAP` (between decades, 0) / `SLOW_GAP` (between Gray fields, 1) dark LEDs.

| strip | SPI, pins clk / data | LEDs 21..0 (front view as built: LED 0 right, slow strip on top; README.md) |
|---|---|---|
| fast | VSPI 18 / 23 | REF (21), gap (20), Johnson 100 ms (19-15), 10 ms (14-10), 1 ms (9-5), 0.1 ms (4-0) |
| slow | HSPI 14 / 13 | FIX (21), ON = REF (20), Gray hours (19-14), colon (13), minutes (12-7), colon (6), seconds (5-0) |

- Colours (2026-12-24): per part, each lit channel at 255 only (bits COL_R 4 / G 2 / B 1, mixes): `FAST_COLORS`
  per decade, `FAST_REF_COLOR`, `SEC_COLOR` red / `MIN_COLOR` green / `HOUR_COLOR` blue (owner's test),
  `SLOW_REF_COLOR`, `FIX_COLOR`; live: serial `C <part> <colour>` (0..3, F, S, M, H, T, R, X, *; r g b w).
  Extra LEDs in two-channel mixes since 2026-12-24 (owner: tell them apart): both REF / ON magenta, FIX yellow.
  Since 2026-12-24 evening (owner): slow LEDs 6 / 13 are magenta colons (`K_SEP`, `SLOW_SEP`), blinking .0-.5 s
  (`SEP_BLINK`); ON / FIX steady with a GPS fix, alternating without (ON .0-.5, FIX .5-1); the slow strip is
  written at .0 and .5 s. `late max` 2-7 us at one step when the status line prints near mid-second (seen
  before the change too, 1-2 us): a quiet status mode would remove it.
- Brightness: `GLOBAL_DEFAULT` 2 since 2026-12-24 (owner; 1 = the lowest lit, 0 off), was 6; SK9822 global = LED current, no PWM, so
  dimming there keeps the timing (a genuine APA102's global is a slow PWM: 31 + filter). `G 0..31` live.
- Suggested before cutting (2026-12-22, owner has more tape): a **1 s Johnson decade** on the fast strip
  (exposures 0.5-5 s, where the 100 ms decade switches twice and the Gray seconds give one equation
  only): fast 27, or 31 with one gap between decades. Not built: waits for the owner's cut lengths.

- Gray fields LSB first: seconds g(s + 2), minutes g(m + 2), **hours 6 bits g(h + 20)** (codes 20..43 of
  64, cyclic; the owner wanted 3 x 6). At a carry several fields change at the same instant (one LED each).
- REF on the fast strip (`FAST_REF` 1, behind a gap): each strip has its own brightness reference.
- Alternatives discussed and set aside: one 17-bit Gray of the second of the day v -> g(v + 22336)
  (cyclic, one LED per second always; still in the firmware as `SLOW_DAY_GRAY 1`); Gray-coded BCD digits
  (20 LEDs, several LEDs per carry, hour tens 0..2 not cyclic in 2 bits).
- Microsecond decades do not fit an APA102 chain: a 10 us step is shorter than a 5-LED partial transfer,
  and the LED's own PWM (APA102 ~19 kHz, SK9822 ~4.7 kHz) may delay a switch by up to one PWM period:
  measure with a photodiode first (this decides whether even the 0.1 ms decade is good). Real us steps
  would need plain LEDs on GPIOs (one GPIO_OUT_W1TS/W1TC write switches them together).
- Mount both strips along the sensor rows (horizontal in the image): each strip lies in a few rows, so
  the rolling shutter does not spread it in time.

## Firmware V0.0 (2026-12-18, `firmware/testclock_esp32/`)

Arduino sketch (`testclock_esp32.ino` + `clock_types.h`: the types sit in a header because the Arduino
prototype generator puts function prototypes above structs in the .ino). Build / flash:
`arduino-cli compile --fqbn esp32:esp32:esp32 .` and `arduino-cli upload --fqbn esp32:esp32:esp32 -p /dev/ttyUSB0 .`
(core 4.0.0, 341 kB).

- Core 1: `face_task` at top priority, `loop()` deleted. Per 0.1 ms step: build the next frames into the
  second DMA buffer while the last transfer still runs (double buffer), `polling_end` the last, busy-wait
  on `esp_timer_get_time()` to the step minus `LEAD_US`, `spi_device_polling_start` fast, then slow (only at
  full seconds and after a resync). ESP-IDF spi_master directly, not Arduino's SPI class.
- Core 0: `io_task`: Serial (begun there so the UART interrupt is on core 0), GPS UART2, PPS interrupt,
  commands, a status line each second.
- Measured on the board: 10,000 steps / s, wait exit within the 1 us timer resolution (0 us late in every
  second checked; before double buffering the full-second steps ran 4-6 us late), `spi_device_polling_start`
  takes a constant 10 us -> `LEAD_US` 12 for now (to calibrate: scope GPIO 2 vs GPIO 23, photodiode on fast
  LED 0). Transfer 36 us per 20-LED strip at 20 MHz. The slow strip starts ~10 us after the fast one (fixed).
- Frames: start 4 zero bytes, LED `0xE0 | global`, B, G, R (one channel 255, `CHANNEL` green), end 4 zero
  bytes (SK9822 reset) + n/16 bytes of zeros (n/2 extra clocks). `GLOBAL_DEFAULT` 31 (APA102 global
  brightness is a slow PWM: dim with a filter). SK9822 may latch at the zero frame, not as data passes: check.
- Time model `utc_us = base_utc + (local - base_local) * rate`, `gen` bumps on a jump -> the face task
  resyncs. Demo: starts at 2026-01-01 00:00:00, set by `U <unix>[.f]` (`echo "U $(date -u +%s.%N)"`),
  `T hh:mm:ss[.f]`, `D yyyy-mm-dd`; ignored while locked.
- GPS (written, untested): PPS ISR stores esp_timer; RMC status A with the date, assigned to the PPS < 0.9 s
  before it; rate as an EMA of 1e6 / PPS period (periods within 200 ppm); re-anchor at every PPS, resync
  only when the PPS is > 50 us off the model; FIX off after 1.5 s without PPS (the clock runs on).
- Commands: `A` all on, `O` all off, `R` run, `G 0..31`, `L` layout, `X` self test, `?`.
  Status: date / time, mode, demo|gps, fix, steps, late max (at which us of the second), > 2 us count, SPI
  start min..max, resyncs (+ rate ppm and PPS residual with GPS).
- Self test (boot and `X`, on copies of the strips: the face task owns the real ones): 2 s of steps across
  midnight, each decade changes exactly one LED at its own steps and none otherwise; a whole day of seconds,
  at most one LED per field per second, all codes distinct (for the day Gray). Passes on the board.
- Marker GPIO 2 high at each full second (at the trigger moment, register write), low at the half second.

Next with the hardware: `A` to see all 40 LEDs; scope GPIO 2 vs GPIO 23 (when bits leave in the 10 us
driver call); photodiode on fast LED 0 (switching delay / jitter from the LED's PWM); then the GPS.

## Open questions for the owner

- Exact strip (APA102 or SK9822), LED pitch.
- Pins as wired (V0.0 defaults above).
- How the camera sees the clock (distance, lens / telescope, defocus): whether gaps between groups are needed.

## Current files (2026-12-18)

- `firmware/testclock_esp32/`: firmware V0.0 (above).
- `testclock/face.py`, `testclock/decode.py`: the **BCD prototype** (52 LEDs, staged fit; works to
  10-50 us for exposures <= 8 ms, misses at ~200 ms, ~4 s per frame). To be replaced: `face.py` must mirror
  the firmware's two-strip layout.
- `tests/`, `hardware/`: empty.

## Camera test 1 (2026-12-24, owner: Data/FlashTest_CLOCK, read-only)

VEYE IMX265M, GPS-triggered (camera stamps = truth), 50 fps, ROI 1976 x 396, 500 frames each, clock NOT on
GPS and not set (time since boot, crystal). Lightly defocused (rings ~55 px, pitch 79.4 px); both strips
mirrored in the image (physical LED j at image position 21 - j), slow row y 93, fast row y 317.
Exposures 0.994 ms / 16.3 dB, 4.993 ms / 3.2 dB, 16.0 ms / 0 dB (this one clips: ~12000 px at 4094).
Analysis scripts in the session scratch (leds.py, model.py, joint.py; not kept): LED flux in r 32 px
circles, forward model of the firmware's on-times per LED (Johnson F_sq closed form, Gray per second,
switch delays), per-LED gain + offset, clock offset + drift + exposure fitted.
- REF steady to 0.5 % even at 1 ms: SK9822 global brightness is current, no PWM flicker.
- LED gains differ by up to ~15 % (some LEDs at 0.85 of REF): per-LED gains are needed.
- Joint fit 1 ms + 5 ms (shared LED ratios, one offset + drift): drift -8.73 +- 0.05 ppm (crystal),
  exposure fitted 1025.8 +- 4.9 us (set 994) and 5036 +- 8 us (set 4993): +30..40 us (camera exposes
  longer than its setting, or LED afterglow: to separate), per-frame clock time rms 5.6 us / 8.7 us.
- Lesson for the test design: 50 fps = 20 ms is a multiple of the 1 ms and 10 ms decade periods, so the
  fine decades show the same phase in every frame and a free per-LED gain absorbs it; the 0.1 ms decade
  reads exactly 0.5 for exposures of whole ms. Next tests: an all-on clip (`A`) per setting for the LED
  gains, a frame rate that is not a divisor (e.g. 47 fps or free run), exposures not whole ms
  (e.g. 0.37, 2.3 ms), no clipping, and the clock set (NTP / GPS) to compare absolute times.

## Camera test 2 (2026-12-24 05:59 / 06:03 UTC, Data/FlashTest_CLOCK, read-only)

Same camera, re-aligned and focused (spots ~15 px; the slow strip slightly crooked, +-8 px), exposure set
0.01 ms, recorded 26 us (the IMX265's minimum), 20 dB, 50 fps, 1027 + 250 frames. Clock NTP-set (with
the restart). Colours: seconds red (~0.3 of REF on the mono sensor), minutes green, hours blue.
- Full decode per frame (Gray H:M:S + 4 Johnson decades, 0.1 ms steps): clock - camera -251.4 ms in all
  918 clean frames (spread = the 0.1 ms resolution); 4 min later -252.4 ms (crystal, ~ -4.6 ppm).
  The 251 ms: the NTP restart lost the boot (fixed: no restart). The camera's GPS stamps are fine.
- Direct method (scripts clk2/edges.py, scratch): frames with exactly one 0.1 ms LED partly lit (131 / 46),
  share from the LED's own on / off levels -> the step boundary inside the 26 us exposure; clock time of
  the boundary from the decoded state + the LED's switch delay. Per-frame offset scatter around a line:
  4.5 us rms (20 s) / 6.7 us (5 s) with T = 26 us: camera trigger + clock + LED together.
- All events were LEDs turning OFF (50 fps froze the 0.1 ms decade in states 6-8): T cannot be separated
  from the offset; needs rising events: a frame rate that is not a divisor of 10 ms.
- The forward-model fit (test 1's model.py) fails at 26 us: shares are 0/1 almost everywhere (flat cost).

## Camera test 3 (2026-12-24 06:21-06:22 UTC, 54 fps, 26 us, Data/FlashTest_CLOCK)

54 fps (18.5185 ms, not a divisor of 10 ms): rising and falling 0.1 ms LEDs both seen. Results:
- 06:22:19 and 06:22:39: clock - camera -257.59 / -257.68 ms (consistent with test 2 + -4.5 ppm), drift
  -4.3 / -4.4 ppm, exposure from rising = falling 25.75 / 26.75 us (recorded 26: the camera's exposure is
  right), per-frame scatter 3.3 us rms (camera trigger + clock + LEDs together).
- 06:21:00 (started exactly on the second): -275.74 ms = 18.5 ms off = ONE FRAME at 54 fps; uniform
  over the recording; exposure fit inconsistent. The camera's stamps are computed, not measured
  (TRIGGER 'GPS timepulse 54 fps', stamp = second + 2 ms + k x 18.5185 ms): capture/timing.py
  PulseStamper rounds (arrival UTC - lag guess 'frame period + ~3 ms') to the pulse grid, right only
  within half a period (9.3 ms at 54 fps), and clock.observe() learns from the assignment, so one wrong
  match stays for the recording. Trigger of the slip not found yet (start on the second? a rate change
  50 -> 54 just before? the lag guess?). OPEN, important for occultation timing: the test clock is the
  way to catch it; check the camera's lag at each rate and add a check (e.g. the slip-free 1 Hz anchor).

## Camera test 4 (2026-12-24 06:47-06:59 UTC, run from here over SSH: percy@raspberrypi.local)

Clock: no-restart firmware + `Q` (exact time query): PC - clock +41.6 ms after one NTP sync (the ESP's SNTP
has no delay compensation; each boot's sync lands differently: compare offsets only within one clock boot).
Pi: ~/clocktest/run.sh RATE LEAD DUR TAG (fresh `pystarlight camera --trigger gps --gps-rate 54
--exposure 0.026 --gain 20 --roi 24,492,1976,396 --record-dir ~/clocktest --record-start <now+LEAD>`,
QT_QPA_PLATFORM=offscreen, SIGINT after). Analysis here: scratch clk3/one.py (LED fluxes, decode.py,
edges.py with a robust line: one misread event at a decade rollover per recording had faked "jitter").
- 5 fresh starts (each a 1 -> 54 Hz change + the re-anchoring 20 s before a timed start): clock - camera
  -21.261, -22.908, -23.388, -23.870, -24.352 ms = one line at -4.4 ppm (to ~10 us): NO slip.
  Exposure 23.75-27.0 us (recorded 26), per-frame scatter 3.3 us rms.
- Re-analysed test 3: 06:21:00 is one frame off (-18.51 ms vs 06:22:19 after drift, exact to 10 us);
  it was the first recording after the owner switched 50 -> 54 fps INSIDE the running GUI (stamper and
  GpsClock carried over the change). Not reproduced from the command line. Next: in-app rate changes.
- Code facts: GpsClock learns pulse times only from frames (frame start - lag) and its docstring says the
  bursts catch a wrong second, "not single-pulse slips"; VEYE frame times are V4L2 driver timestamps.

## Camera test 5 (2026-12-24 07:09-07:12 UTC, owner's GUI, same clock boot as test 4)

ROI 8,560,2032x320. 50 next-min / 54 after the change next-min (the 06:21 slip case) / 54 now / 50 / 54 now
/ 54 next-min: clock - camera -27.1 (50 fps, 0.1 ms read), -27.299, -27.419, -27.6 (50), -27.680,
-27.831 ms: all on the -4.4 ppm line of test 4 -> NO slip. Exposure 26.0-27.75 us, scatter 3.2-3.35 us.
Together with test 4: 11 recordings, 0 slips; the single slip (06:21:00, test 3) is not reproduced: rare,
cause still open. Ideas: a slip check in the capture (TIM-TP arrival vs the clock's pulse grid can resolve
half a period at 54 Hz?; or the 1 Hz bursts with a tighter tolerance), and the test clock as a routine
check. The Pi desktop can be grabbed over SSH: XDG_RUNTIME_DIR=/run/user/$(id -u) WAYLAND_DISPLAY=wayland-0
grim -s 0.5 /tmp/pi_screen.png.

## Overnight test (started 2026-12-24 07:23 UTC, until 12:00 UTC, on the Pi, detached)

~/clocktest/ana/night.py (+ leds.py, model.py, decode.py, edges.py; a copy of the scratch scripts): loop of
fresh `pystarlight camera` starts (GPS trigger, rate 54 x7 / 50 x2 / 30 x1, record start 20-150 s after the
start, 10 s), analysis on the Pi (~9 s), one line in ~/clocktest/night.csv (offset_ms = edges fit,
decode_ms = 0.1 ms readout, pred_ms / jump_ms = against the running line of the good ones), recording
deleted unless suspect (|jump| > 1 ms, no analysis, or scatter > 15 us at 54 fps -> ~/clocktest/keep/).
App output: ~/clocktest/night_app.log; progress: ~/clocktest/night.out. Stop early: touch ~/clocktest/STOP.
It waits while another camera app runs (its pgrep also matches an ssh command line containing
'pystarlight camera': harmless, it retries every 60 s). First result 07:25:06 (50 fps): -31.4 ms vs
-31.3 predicted from test 4/5: alignment and clock boot OK. Morning: read night.csv, look at keep/.

### Overnight result (2026-12-24 07:23-12:02 UTC): 135 recordings, 4 stamp slips

- Slips (jump vs the running line): 08:08:19 30 fps +33.32 ms (1 frame), 08:25:55 54 fps +18.55 (1),
  10:43:49 54 fps +18.53 (1), 11:17:35 50 fps +39.98 (2 frames). Rate: 2/94 at 54, 1/28 at 50, 1/13 at 30.
- All other recordings: 124 on the line within 32 us rms (max 111 us, temperature drift); 54 fps scatter
  3.31 us (max 3.45), exposure 26.25 us (25.0-28.0), drift within recordings -4.44 ppm.
- 4 more kept (09:16:46, 09:22:46, 09:40:46, 10:31:54, 54 fps) are NOT slips (0.1 ms decode on the line);
  the edges fit failed there (exposure -119 us): an analysis bug still to find (files in ~/clocktest/keep).
- CAUSE (strong): the app steps the Pi's system clock from GPS UTC (sysclock, "not while recording", but
  during anchoring): runs without a step 81 clean / 0 slips; with exactly one step (+20.7..+37.0 ms)
  39 clean / 4 slips; with two steps 11 clean. Slips all positive (stamps one frame early), as the steps.
  Wall-clock time enters the timing path only by a round trip: veye_mvcam.py:343 driver CLOCK_MONOTONIC ->
  utc_ns via REALTIME at dequeue, timing.py:522 PulseStamper back via pi_minus_mono_ns(). A step between
  the two (ms with GIL contention) misplaces a frame by the step; GpsClock.observe learns it while freshly
  anchored (few samples) and the wrong pulse stays for the recording.
- FIX (not done yet): pass the driver's monotonic time to the stamper (no REALTIME round trip; all
  backends), and/or no system-clock step while GPS stamping is active / within N s before a recording, and
  outlier rejection in GpsClock.observe. Then rerun the night test (same script) to confirm 0 slips.

## Fix + test series 2 (2026-12-24 16:37-20:30 UTC)

Fix (here, uncommitted; copied into the Pi's ~/PyStarLight as uncommitted changes): backends carry the
driver's CLOCK_MONOTONIC stamp (veye_mvcam / v4l2_cam Buffer.mono_ns; asi_cam: monotonic on arrival, through
its ready queue), acquisition passes it, PulseStamper(frame_ns, mono_ns) uses it (no Pi-clock round trip;
Aravis still converts); GpsClock.observe rejects a sample > OUTLIER_NS (2 ms) off the fit unless OUTLIER_RUN
(5) in a row; PYSTARLIGHT_TIMING_DEBUG=1 prints the anchoring (offset spread, burst lag) and the first 30
frames' est - pulse + margin after each stamper start / rate change. Tests: test_capture.py
test_stamper_takes_the_drivers_monotonic_time, test_gps_clock_does_not_learn_a_single_outlier.
Margins seen (debug): burst lag 95.8 ms (window 500 ms, camera lag 1.03 ms: second label safe), anchoring
offsets spread 11 us (tolerance 20 ms), 54 Hz est - pulse +2..+16 us = margin 9.25 ms of 9.26 (one frame
0.8 ms): the phase is never tight -> slips were a disturbance (the steps), not a thin margin.
Series 2: night.py --csv ~/clocktest/night2.csv --keep ~/clocktest/keep2 --lead 20,90 --end 20:30
(debug on). Expect 0 slips (night 1 rate: ~3 %, i.e. 3-5 in ~130 runs).

### Series 2 result (2026-12-24 16:38-18:44 UTC, then stopped)

78 recordings with the fixed stamper (driver monotonic time): **0 one-frame slips** (night 1's rate, 4 in
135, would predict ~2). 75 analysed: camera - clock offset follows the clock crystal (-4.48 ppm) with a
residual of 0.2 ms rms; scatter 3.3 us median. 2 runs off by ~1-1.5 ms are fits that failed (50 fps: scatter
0, exposure 0, the commensurate case; one 30 fps run: exposure -44 us, scatter 21 us), not slips; 1 more
suspect (exposure -120 us, the known edges failure), 2 without events. From 18:45 the runs fail: the clock
was reflashed and moved (colons, ON / FIX blink), so the series was stopped at 19:14 for the owner's
re-alignment. Kept recordings on the Pi: `~/clocktest/keep2` 14 GB, `~/clocktest/keep` 6 GB (delete when done).
Analysis scripts: slow reference = 90th percentile of slow LED 20 (ON blinks without a GPS fix).

### Owner's GPS recording 2026-12-24 19:17:00 UTC (54 fps, 26 us, ROI y 200, 5 s, new face)

`~/PyStarLightData/2026-12-24/FlashTest_CLOCK/..._20261224T191700Z.ravf` (owner's, read only), analysed with
`~/clocktest/ana/owner.py` (any ROI: background = frame median). 57 events (29 rising / 28 falling):
exposure 26.75 us (recorded 26), clock - camera **-43.253 ms** (the clock's NTP start), drift -4.68 ppm,
scatter 3.26 us rms, 0 outliers; decode: all 219 clean frames -43.3 ms. Analysis bug found and fixed in
both scripts: a Gray bit on in only 1-2 frames (seconds bit 5 at :59) failed the p99 "lit" test, one event
came out 1 s off, and the plain least-squares start of the robust line was dragged by it (all 56 good
events "outliers", exposure at the -120 us bound: the earlier unexplained -120 us runs were most likely
this). Now: per-LED max for lit / levels, robust line starts from the median offset (1 ms gate).
Test recordings on the Pi deleted at the owner's request (keep, keep2, 2026-12-23: ~22 GB).

### Owner's 65 s GPS recording 2026-12-24 19:40:00 UTC (54 fps, 26 us, 3510 frames) + player decoder

Player panel Test clock (`capture/testclock.py`, playing only: no version bump, no CHANGELOG, owner).
Run on the Pi with a copy in `~/clocktest/ana/` (`tc_pi.py`): 3426 of 3510 frames read (84: a carry in
the exposure), 763 edge events (416 rising): clock - camera -49.289 ms at 19:40:00 (= -43.25 at 19:17
plus -4.4 ppm x 23 min), drift -4.39 ppm, scatter **3.34 us rms, |res| 99 % 6.3 us, max < 12 us**, no
trend over the 65 s (10 s means within +-0.3 us), exposure fit 26.75 us. Decoder bug found on it and
fixed: at a 1 ms carry (LED 4 off, 9 -> 0) the slower decades' LEDs latch 1.6-8 us later, so a frame
that reads shows the 1 ms digit before the carry: count the switch from the state before + 0.1 ms
(13 events were 1 ms off). The scratch scripts (edges.py) have the same flaw, unfixed: use testclock.

### Long exposure: owner's 10 fps / 91 ms recording 2026-12-24 20:12:00 UTC (90 s, pinhole stop)

Decoder extended (`_decode_long`, exposures >= 0.1 ms): the slowest decade whose LEDs switch at most
once (T < 5 steps) times the frame; carries into slower decades / seconds: partly lit -> state before,
fully lit or dark -> before if the carry came late in the exposure, after if early (share of LED 4 of
the timing decade); levels = medians of clearly on / off frames (the max sat ~3 sigma high: at 99 ms
that biased the offset by 0.17 ms in the simulation); locate finds the fast strip by its pattern (at
long exposures its faster decades are a steady 50 %, the slow strip varies more: the player's auto
pick failed on this recording before the fix). Result: 900 of 901 frames, scatter 623 us rms per frame
(share noise 0.007 x 91 ms), clock - camera **-57.374 +- 0.021 ms**, drift -4.47 ppm. The trend of the
26 us recordings (-43.253 at 19:17, -49.289 at 19:40: -4.374 ppm) predicts -57.687 ms: +0.31 ms. 10 fps
is commensurate with the 100 ms decade (every frame meets it at the same phase: shares 0.42 on / 0.58 off
in all frames), so start and exposure length are degenerate: +0.31 ms = the start 0.31 ms later, or the
exposure ~0.54 ms shorter than the recorded 90.995 ms. Next: 9 fps, 99 ms (phase moves 11 ms per frame).

### 10 fps / 9 fps long exposures 20:19 and 20:22 + decoder fixes (2026-12-24 evening)

- Levels: an LED not seen clearly on in >= 3 frames takes its block's on level (minute LED 10 was lit only
  partly, in the one frame of its change: hi = that partial value -> "seconds do not read" at frame 0);
  "lit at all" judged per block (red seconds ~4x dimmer than magenta ON).
- **Neighbour spill**: an off LED shows 1.6-2 % of each neighbour's light (pinhole stop's halo; 0.8-1.2 % at
  the 26 us recording). Without correction a partly lit LED next to dark ones reads ~1.2 % low: at 99 ms a
  2.4 ms split between LEDs coming on (-61.4 ms) and going off (-59.1 ms); their mean was right. Now
  `levels` estimates c per strip from clearly-off LEDs, `unmix` subtracts c (f[j-1] + f[j+1]) first.
- Results with it (clock - camera at the first frame / trend of the 26 us recordings, -4.374 ppm):
  20:12 10 fps 91 ms -57.55 / -57.69; 20:19 10 fps 91 ms -59.49 / -59.53; 20:22 9 fps 99 ms -60.19 / -60.31.
  Scatter per frame 267-347 us (was 600-1180). Left: 0.3-0.5 ms on/off split, which fits an exposure
  ~0.9 ms longer than recorded (9 fps fit 99.83 vs 98.94 ms): tentative. Stamps sit at +5 ms after each
  GPS second (trigger offset).

### Start / end / length: 9 fps 26 us (21:07) and 6 fps 155.66 ms (21:49)

- 21:07, 9 fps, shortest exposure (the camera's minimum is 26 us): 128 events, free fit (start, drift,
  length): start - stamp -72.3847 ms +- 0.8 us, length 26.6 +- 1.2 us, end -72.3581 ms; scatter 3.34 us as
  at 54 fps. -0.26 ms from the 19:40 line extrapolated over 87 min: the free crystal (0.05 ppm), not the
  camera. Script `~/clocktest/ana/startend.py` (uses the first edge per frame only).
- 20:22 (99 ms) by the same fit: start +- 32 us, length 99.83 +- 0.045 ms vs recorded 98.94.
- 21:49, 6 fps, 155.66 ms: decoder now solves start + length per frame from >= 2 switching LEDs
  (`Reading.length`): 260 of 390 frames, length 154.80 ms, 490 us rms (0.3 %), start 401 us rms; 1-LED
  frames with the recorded length sit 1 ms off (recorded length ~0.85 ms long?). Recorded vs measured:
  -0.55 % here, +0.9 % at 99 ms: opposite signs -> likely a level scale error (spill 2.3 %, correction
  first order), not the camera. Precision ~0.3 % per frame either way (owner asked for 10 %).

### Slow whole-number rates and the calibration window (2026-12-24 night)

- Owner: "slow rates do not check out" (4 fps 200 ms 22:16, 1 fps 500 ms 22:19). Causes: (1) the slow strip
  was placed 2 LEDs off (trial placement scored by decoding, but nothing decoded): now fixed to the fast
  strip's columns (owner: strips mounted rigidly, LED j above LED j); (2) strip "dark" = median of all
  minima, a lit level when the minutes / hours bits stay on through a short clip: now the gap (fast) or
  the 3 darkest minima (slow); own off level only within 3 % of dark; (3) at whole-number rates every
  frame meets the clock's 1 s cycle at the same 1 / 2 / 4 / 6 / 9 phases: at 1 fps no 100 ms LED is ever
  fully lit -> no levels from the clip itself; at 4 fps per-phase lengths 193 / 203 / 197 / 203 ms.
- Calibration window (owner: at the full minute + 1 s, default OFF, a physical switch): firmware
  `CAL_PIN` 33 to GND (pull-up), `CAL_START_S` 1, `CAL_LEN_S` 2 (2 s so a 0.5 s exposure at the clip's
  .915 phase fits inside), serial `K` toggles too, status `cal on/off`: all LEDs on (gap dark). Decoder:
  `calibration_frames` (all lit LEDs >= 85 % of their brightest, Gray bits part of it: never by chance,
  22:40:40), levels' hi from them (`Levels.cal`), frames with all 18 Gray bits > 85 %: "calibration",
  all > 6 %: "touches the calibration window". Test at 1 fps 0.5 s (simulated). Firmware compiled, NOT
  flashed (clock far away), switch not wired yet.
- Results after (1)-(2): 6 fps length 155.35 ms vs recorded 155.66 (-0.2 %), 473 us rms; 4 fps 198.96 ms,
  1.86 ms rms; 1 fps unreadable until a clip with the window.

### Calibration window live + 54 fps 4.936 ms (23:09) + free fit (2026-12-24 late)

- Firmware with the window flashed 23:00 UTC, switch on GPIO 33 wired and on (`cal on`); timing normal.
- 23:09 clip, 54 fps, 4.936 ms: 108 calibration frames (:01.02-:03.00 = 2 s x 54). LEDs ~1.5-2 % dimmer in
  the window (supply sag, varies along the strip): window levels now only for LEDs never fully lit in
  normal frames (or own level < 95 % of it: constant partial share), scaled by REF (slow: ON) outside /
  inside. Fixes: up to 5 LEDs switching -> the order whose starts agree (spread); the "carry came early"
  shift only for decades the carry reaches (frames 0.1 / 0.9 s off before).
- `summarize` free fit over all edges (start, drift, length; replaces the bounded exposure scan):
  26 us -> 25.9 / 26.6 us; **4.936 ms -> 4.742 +- 0.008 ms (-3.9 %)**; 98.94 -> 99.40; 155.66 -> 155.25;
  199.99 -> 199.35 ms. The 4.9 ms setting is clearly shorter than recorded: check what the VEYE driver
  programs. Summary lines: start / end / centre (clock - stamp at the first frame) and exposure +- err.
