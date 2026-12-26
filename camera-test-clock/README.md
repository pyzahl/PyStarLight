# camera-test-clock

The test clock is an LED clock that a camera films. The ESP32 drives two SK9822 / APA102 strips of 22 LEDs each. From
the LEDs, each frame gives its own exposure start and length to 0.1 ms or better. Compare those with the
recording's time stamps to get the camera's timing offset, jitter, exposure and dropped frames.

- Firmware: `firmware/testclock_esp32/` (Arduino sketch, ESP32 core 4.0.0).
- Build and upload: `firmware/flash.sh` (`-c` compile only, `-m` serial monitor after, `-p PORT`).
- Design notes, decisions and test results: `memory.md`.

## LED layout

LED 0 is the data input end of each strip (DI / CI, where the arrows on the tape point away).

The drawing is the clock's front view, as built: slow strip (H:M:S) on top, fast strip below, LED 0 on
the right. Hours are on the left, seconds on the right, and each Gray field reads MSB first, like a binary number.

```
SLOW strip (HSPI, CLK GPIO 14, DATA GPIO 13): updated at each full second

 LED     21     | 20  |19 18 17 16 15 14 |13 |12 11 10  9  8  7 | 6 | 5  4  3  2  1  0
        FIX       ON   [  hours, Gray    ]  : [ minutes, Gray  ]  : [ seconds, Gray  ]
     GPS lock     REF   bit 5 .. bit 0         bit 5 .. bit 0         bit 5 .. bit 0   <- data in
     (no fix: ON and FIX blink alternately)  colons blink 1 Hz

FAST strip (VSPI, CLK GPIO 18, DATA GPIO 23): updated every 0.1 ms

 LED     21     | 20  |19 18 17 16 15 |14 13 12 11 10 | 9  8  7  6  5 | 4  3  2  1  0
        REF       gap  [  100 ms     ] [   10 ms     ] [   1 ms      ] [  0.1 ms     ]
     always on    dark  Johnson 5       Johnson 5       Johnson 5       Johnson 5     <- data in
```

| strip | LEDs | block | code | default colour |
|---|---|---|---|---|
| slow | 21 | FIX | GPS lock: on; no lock: on from .5 to 1.0 s | **yellow** |
| slow | 20 | ON (REF) | GPS lock: on; no lock: on from .0 to .5 s | **magenta** |
| slow | 19-14 | hours 0-23 (UTC) | cyclic 6-bit Gray of h + 20, LSB at LED 14 | blue |
| slow | 13 | colon | on from .0 to .5 s | **magenta** |
| slow | 12-7 | minutes 0-59 | cyclic 6-bit Gray of m + 2, LSB at LED 7 | green |
| slow | 6 | colon | on from .0 to .5 s | **magenta** |
| slow | 5-0 | seconds 0-59 | cyclic 6-bit Gray of s + 2, LSB at LED 0 | red |
| fast | 21 | REF | always on | **magenta** |
| fast | 20 | gap | always dark | |
| fast | 19-15 | 100 ms decade | Johnson | green |
| fast | 14-10 | 10 ms decade | Johnson | green |
| fast | 9-5 | 1 ms decade | Johnson | green |
| fast | 4-0 | 0.1 ms decade | Johnson, states 0-9 | green |

Colour rule: data LEDs in one pure colour (one channel), extra LEDs in mixes of two channels
(magenta = R + B, yellow = R + G), so they stand out at a glance. In a mono camera a mixed LED looks about
twice as bright as a data LED. That does not matter for the analysis: each LED is scaled by its own on and off levels.

`L` on the serial line prints the layout as the firmware built it, LED by LED with colours.

The camera image shows whatever the optics make of this view: it may be mirrored or rotated, and the
analysis has to find the strips and their direction in the image.
Mount the strips along the sensor rows, so the rolling shutter does not spread one strip in time.

## Functional blocks

### Fast strip: four Johnson decades

Each decade is a 5-LED Johnson counter with 10 states. Exactly one LED changes per step, the wrap from 9 to
0 included. LED i is on in states i+1 to i+5 (drawn LED 4 ... LED 0, the decade's lowest LED on the right):

```
0: ○○○○○   1: ○○○○●   2: ○○○●●   3: ○○●●●   4: ○●●●●
5: ●●●●●   6: ●●●●○   7: ●●●○○   8: ●●○○○   9: ●○○○○
```

Decoding: with n LEDs lit, state = n if LED 0 is on, otherwise (10 - n) mod 10.

The decades show the 0.1 ms, 1 ms, 10 ms and 100 ms digits of the UTC second. The 0.1 ms decade steps every
100 µs. In a frame, an LED that is partly lit is one that switched during the exposure. Its share of the
full-on level places the switch in the exposure. A single frame thus gives both the exposure start and its length.

### Slow strip: time of day in Gray code

Seconds, minutes and hours are 6-bit cyclic Gray codes, LSB at the lower LED number. The offsets (+2, +2,
+20) make each range cyclic: 59 to 0 and 23 to 0 change one LED too. A field changes at most one LED per
second. At a carry (xx:59 to xx+1:00) one LED changes in each field that rolls over, all at the same moment.

Decoding: value = inverse Gray of the 6 bits, minus the offset (2 for seconds and minutes, 20 for hours).

The slow strip is written at the full second and at the half second, about 10 µs after the fast strip
starts. That delay is fixed. The Gray fields change only at the full second; at the half second only the
colons and the ON / FIX blink change.

### Special LEDs

- **Gap (fast LED 20)**: always dark, even in all-on mode. It keeps REF apart from the 100 ms decade.
- **Colons (slow LEDs 6 and 13)**: magenta, H:M:S separators. They blink at 1 Hz: on from each full
  second to the half second, in step with the GPIO 2 marker.
- **REF (fast LED 21)**: always on while the clock runs. It gives the fast strip a brightness scale per
  frame (the full-on level) and marks where the strip lies in the image.
- **ON (slow LED 20) and FIX (slow LED 21)**: both steady on while the clock is locked to the GPS pulse
  (PPS plus a valid RMC sentence). Without a lock they blink alternately: ON from .0 to .5 s, FIX from .5
  to 1.0 s. That means the time comes from NTP, the serial line or the boot default: good for the 0.1 ms
  pattern and the exposure, not for absolute UTC. The lock counts as lost 1.5 s after the last PPS.
- **Calibration window** (off by default): with a switch from **GPIO 33 to GND** closed (or serial
  `K`), all LEDs (the gap aside) are on from second :01 to :03 of every minute (`CAL_START_S`,
  `CAL_LEN_S`). Frames fully inside give the decoder each LED's full brightness at the recording's
  own exposure and gain; frames touching the window give no time. Needed for slow, whole-number
  frame rates (1-4 fps), where every frame meets the clock at the same few phases and no LED is ever
  fully lit by the clock's own pattern. Start such recordings at the full minute.
- All LEDs are dark while the clock waits for NTP at boot (see below).

## Time sources

The status line, sent once per second over USB, names the source: `boot`, `serial`, `ntp` or `gps`.

1. **Boot**: the clock starts at 2026-01-01 00:00:00 and runs on the ESP32 crystal (about -4 ppm on the
   owner's board).
2. **NTP at boot**: only if `firmware/testclock_esp32/secrets.h` exists (git-ignored; template
   `secrets_example.h`: `WIFI_SSID`, `WIFI_PASS`, optional `NTP_SERVER`).
   - The LEDs go dark and the strips get no clock signal while WiFi is on, to keep the LEDs from
     interfering with the radio.
   - The clock takes one SNTP time, falling back to the router as a second server.
   - Then WiFi is switched off and unloaded.
   - The result is typically 10-50 ms off UTC; once it was +41.6 ms.
   - `N` repeats the sync. It is skipped under GPS lock.
3. **Serial**: `U <unix seconds>[.f]`, `T hh:mm:ss[.f]`, `D yyyy-mm-dd`. All are ignored under GPS lock.
   Example: `echo "U $(date -u +%s.%N)" > /dev/ttyUSB0` (the serial port, 115200 baud).
4. **GPS lock** (u-blox NEO-M8N: PPS on GPIO 4, NMEA on UART2 RX GPIO 16 / TX GPIO 17, 9600 baud, 3.3 V
   levels). This code is written but not yet tested with a module.
   - Every PPS edge is time-stamped in an interrupt.
   - The RMC sentence that follows within 0.9 s (status `A`, with the date) gives the UTC of that edge.
   - Each PPS re-anchors the clock, and the rate is learned from the PPS periods (periods within 200 ppm,
     averaged with a weight of 0.1).
   - The LED pattern is only resynchronised on the first lock, or when a PPS is more than 50 µs off the
     clock's own prediction. Small corrections never make the face jump.
   - ON and FIX stop blinking and stay on. Once locked, the source stays `gps`, and the status line adds the rate (ppm) and the last
     PPS residual (µs).
   - **Holdover**: with no PPS for 1.5 s, ON and FIX blink alternately again, and the clock runs on from the last anchor at the
     learned rate.

## Timing details

- Core 1 runs only the LED task. It waits on the 1 µs timer until `LEAD_US` (12 µs) before each 0.1 ms
  step, then starts the DMA transfers.
- Serial, GPS, the PPS interrupt and WiFi run on core 0.
- Each LED switches as the data passes it, about (32 + 32 i) / 20 MHz after the transfer starts:
  1.6 µs + 1.6 µs per LED. The analysis subtracts this delay.
- The per-step code sits in IRAM. Watch `spi start` in the status after any firmware change: it should
  read 10-11 µs, and it once read 27-45 µs when the code landed badly in the flash cache.
- **Marker, GPIO 2** (the on-board LED on most boards): goes high at each full second, at the moment the
  step starts, and low at the half second. Use it as a scope trigger.
- **Status line and serial traffic**: when the once-per-second status line prints near the middle of the
  second, one step in that second may start 2-7 µs late (`late max`). Avoid long serial output (`L`)
  during a timing recording.
- **Brightness**: `GLOBAL_DEFAULT` 2 out of 31. An SK9822 sets the LED current here (no PWM), so dimming
  does not affect the timing. A genuine APA102 dims by a slow PWM instead: use 31 and a filter.
- **Exposures**: from about 10 µs up to 1 s. Pick a frame rate that is not a multiple of 100 Hz (for
  example 54 fps rather than 50). Otherwise every frame sees the same phase and only one switching
  direction.

## Reading the clock in the player

`pystarlight player RECORDING`, panel **Test clock** (key `t`):

- **Finding the LEDs:** the player finds the two strips by itself, in 40 frames spread over the
  recording (`Find LEDs` repeats this). The strips must lie along the sensor rows, but the ROI and
  mirroring don't matter.
- **For each frame shown, it gives:**
  - the clock's time to its 0.1 ms step;
  - the exposure start, end and centre: to a few µs at short exposures (one 0.1 ms LED switching),
    to ~0.3 % of the exposure at long ones (the 100 ms decade); with two or more LEDs switching
    (exposures over 0.1 s) the frame's own exposure length, else the recorded one;
  - clock − stamp;
  - the clock's GPS state (from ON / FIX).
- **LED marks on the image:** green on, yellow partly lit (with its share), grey off. LED 0 and 21
  of each strip are labelled S / F.
- **Frames without a time:** when a carry (1 ms or more) falls in the exposure, the frame shows
  no time. So does a code that is not valid.
- **All frames:** clock − stamp over the file, drift, scatter, and the exposure that fits best
  (rising and falling edges agree).

The decoder is `src/pystarlight/capture/testclock.py`. Keep its layout in step with the firmware.

## First results and recording tips

VEYE IMX265 on the Pi, GPS-triggered, December 2026. The clock ran on its own crystal (no GPS module
yet, about −4.4 ppm and wandering), so the absolute offset is not yet a GPS-to-GPS comparison.

| clip (UTC) | rate, exposure (recorded) | frames read | exposure measured | clock − stamp |
|---|---|---|---|---|
| 12-24 19:40 | 54 fps, 26 µs | all | 25.9 µs | −49.289 ms, scatter 3.3 µs |
| 12-24 21:07 | 9 fps, 26 µs | all | 26.6 µs | −72.387 ms |
| 12-24 20:22 | 9 fps, 98.94 ms | all | 99.40 ms | |
| 12-24 21:49 | 6 fps, 155.66 ms | all | 155.25 ms (per frame 155.35 ± 0.47) | |
| 12-24 22:16 | 4 fps, 199.99 ms | all | 199.35 ms | |
| 12-24 23:09 | 54 fps, 4.936 ms | all | 4.742 ± 0.008 ms (−3.9 %) | −22.79 ms |
| 12-24 23:23 | 3 fps, 133 ms | all | 132.04 ms (per frame 132.51) | only 3 phases |
| 12-24 23:28 | 54 fps, 0.994 ms | 408 of 540 | 1.0228 ± 0.004 ms (+2.9 %) | 108 calibration frames |
| 12-24 23:12 | 1 fps, 149.99 ms, window on | 59 of 65 | 146.01 ms (−2.7 %, uncertain) | −22.30 ms (recorded exp.) |

- **The 3.3 µs scatter** at 54 fps is a sawtooth about 11 µs wide: probably the camera starting
  the exposure on its line clock, not the clock's ISR latency. The stamps sit about 5 ms after the GPS
  second (trigger delay).
- **The exposure length differs from the recorded value by up to 4 %** (23:09, 23:28): check the VEYE
  exposure setting against the clock with a GPS-locked clock before trusting it.
- **Pick a frame rate that sweeps the clock's phase.** A whole-number rate is commensurate with the
  clock's 1 s cycle, so only a few phases (3 fps: 3) show up. A rate like 2.9 fps (344828 µs period,
  `parse_rate` takes it) or 54 fps sweeps every phase and gives rising and falling edges.
- **1 fps is a single phase.** Every frame looks alike, and each length comes from two LEDs 100 ms
  apart, T = 0.1 s / (1 − s₁ − s₂). A few % of level error becomes a few % of exposure: the 23:12
  result (−2.7 %) is good to ±2-5 %, not to its formal ±0.01 %. The start then leans on the length;
  with the recorded exposure it fits the trend, the free fit is 2.3 ms off. Still within 10 %.
- **Without the calibration window, 1 fps did not read at all;** with it every frame did. Switch it on
  (GPIO 33 to GND, or `K`) for slow rates and start the recording at the full minute.
- **The red seconds LEDs are the weak point:** in the pinhole image about 4× fainter than the others,
  8.5 % noise from frame to frame. The decoder uses each LED's own noise for the partly-lit test.
  Brighter seconds (e.g. yellow, `C S rg` or `SEC_COLOR`) would help.
- **Remaining failures** at 1 ms exposure (about 4 %): a 10 ms / 100 ms carry inside the exposure
  that the carry chain cannot settle.

## Serial commands (115200 baud)

| command | does |
|---|---|
| `U <unix>[.f]`, `T hh:mm:ss[.f]`, `D yyyy-mm-dd` | set the time (not under GPS lock) |
| `N` | NTP sync over WiFi (with `secrets.h`; not under GPS lock) |
| `Q` | print the clock's UTC at the command, in µs since 1970 (`Q 1798...`) |
| `R` / `A` / `O` | run the clock face / all LEDs on (the gap stays dark) / all off |
| `G 0..31` | global brightness (SK9822 current) |
| `C <part> <colour>` | colour: part `0`-`3` fast decade, `F` fast REF, `S` / `M` / `H` seconds / minutes / hours, `T` all three, `P` colons, `R` slow ON, `X` FIX, `*` all; colour from `r` `g` `b` (combined, e.g. `rg` = yellow) or `w` |
| `K` | calibration window on / off (besides the GPIO 33 switch; not kept across a reboot) |
| `L` | print the layout |
| `X` | self test (one LED change per step and per field, all codes distinct) |
| `?` | help |

Status line, once per second:

```
2026-12-24 16:38:54.3 UTC  run  ntp  fix 0  steps 10000  late max 0 us (at .xxxxxx) >2 us 0
    spi start 10..11 us  resync 0  [rate +x.xxx ppm  pps resid x us]  cal off  cpu 240 MHz
```

The status line shows:
- **steps**: 0.1 ms steps in the last second (10000).
- **late max**: the latest step start in that second.
- **>2 us**: steps that started more than 2 µs late.
- **spi start**: how long the driver call took.
- **resync**: pattern restarts.

## Wiring

- Each strip runs on 5 V from its own supply. That supply's ground goes to the ESP32's ground.
- Clock and data are driven at 3.3 V. Short leads work; for long ones use a 74AHCT125 or 74HCT245.
- Power: each lit LED draws about 20 mA at global 31 with one channel. At global 2 it is a few mA.
