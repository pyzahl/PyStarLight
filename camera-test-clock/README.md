# camera-test-clock

The test clock is an LED clock that a camera films. The ESP32 drives two SK9822 / APA102 strips of 22 LEDs each. From
the LEDs, each frame gives its own exposure start and length to 0.1 ms or better. Compare those with the
recording's time stamps to get the camera's timing offset, jitter, exposure and dropped frames.

- Firmware: `firmware/testclock_esp32/` (Arduino sketch, ESP32 core 4.0.0).
- Build and upload: `firmware/flash.sh` (`-c` compile only, `-m` serial monitor after, `-p PORT`).
- Design notes, decisions and test results: `memory.md`.

## LED layout

LED 0 is the data input end of each strip (DI / CI, where the arrows on the tape point away).

```
FAST strip (VSPI, CLK GPIO 18, DATA GPIO 23): updated every 0.1 ms

 LED  0  1  2  3  4 | 5  6  7  8  9 |10 11 12 13 14 |15 16 17 18 19 | 20  | 21
     [  0.1 ms     ] [   1 ms      ] [   10 ms     ] [  100 ms     ]  gap   REF
      Johnson 5      Johnson 5       Johnson 5       Johnson 5       dark   always on

SLOW strip (HSPI, CLK GPIO 14, DATA GPIO 13): updated at each full second

 LED  0  1  2  3  4  5 | 6 | 7  8  9 10 11 12 |13 |14 15 16 17 18 19 | 20 | 21
     [ seconds, Gray  ] gap [ minutes, Gray  ] gap [  hours, Gray    ]  ON   FIX
      bit 0 .. bit 5        bit 0 .. bit 5         bit 0 .. bit 5      REF   GPS lock
```

| strip | LEDs | block | code | default colour |
|---|---|---|---|---|
| fast | 0-4 | 0.1 ms decade | Johnson, states 0-9 | green |
| fast | 5-9 | 1 ms decade | Johnson | green |
| fast | 10-14 | 10 ms decade | Johnson | green |
| fast | 15-19 | 100 ms decade | Johnson | green |
| fast | 20 | gap | always dark | |
| fast | 21 | REF | always on | **magenta** |
| slow | 0-5 | seconds 0-59 | cyclic 6-bit Gray of s + 2, LSB first | red |
| slow | 6 | gap | always dark | |
| slow | 7-12 | minutes 0-59 | cyclic 6-bit Gray of m + 2, LSB first | green |
| slow | 13 | gap | always dark | |
| slow | 14-19 | hours 0-23 (UTC) | cyclic 6-bit Gray of h + 20, LSB first | blue |
| slow | 20 | ON (REF) | always on | **magenta** |
| slow | 21 | FIX | on while GPS-locked | **yellow** |

Colour rule: data LEDs in one pure colour (one channel), extra LEDs in mixes of two channels
(magenta = R + B, yellow = R + G), so they stand out at a glance. In a mono camera a mixed LED looks about
twice as bright as a data LED. That does not matter for the analysis: each LED is scaled by its own on and off levels.

`L` on the serial line prints the layout as the firmware built it, LED by LED with colours.

In the owner's setup the camera sees both strips mirrored: physical LED j sits at image position 21 - j.
Mount the strips along the sensor rows, so the rolling shutter does not spread one strip in time.

## Functional blocks

### Fast strip: four Johnson decades

Each decade is a 5-LED Johnson counter with 10 states. Exactly one LED changes per step, the wrap from 9 to
0 included. LED i is on in states i+1 to i+5:

```
0: ○○○○○   1: ●○○○○   2: ●●○○○   3: ●●●○○   4: ●●●●○
5: ●●●●●   6: ○●●●●   7: ○○●●●   8: ○○○●●   9: ○○○○●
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

The slow strip is written only at the full second, about 10 µs after the fast strip starts. That delay is
fixed and the same every second.

### Special LEDs (2 per strip)

- **Gap (fast LED 20, slow LEDs 6 and 13)**: always dark, even in all-on mode. They separate the blocks in
  the image, and fast LED 20 keeps REF apart from the 100 ms decade.
- **REF (fast LED 21) and ON (slow LED 20)**: always on while the clock runs. Each strip has its own
  brightness scale per frame (the full-on level) and a mark that shows where the strip lies in the image.
  Both are dark while the clock waits for NTP at boot (see below).
- **FIX (slow LED 21)**: on while the clock is locked to the GPS pulse (PPS plus a valid RMC sentence).
  It goes off 1.5 s after the last PPS. Dark FIX means the time comes from NTP, the serial line or the
  boot default: good for the 0.1 ms pattern and the exposure, not for absolute UTC. It is updated with the
  slow strip, once per second.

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
   - FIX goes on. Once locked, the source stays `gps`, and the status line adds the rate (ppm) and the last
     PPS residual (µs).
   - **Holdover**: with no PPS for 1.5 s, FIX goes off, and the clock runs on from the last anchor at the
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
- **Brightness**: `GLOBAL_DEFAULT` 2 out of 31. An SK9822 sets the LED current here (no PWM), so dimming
  does not affect the timing. A genuine APA102 dims by a slow PWM instead: use 31 and a filter.
- **Exposures**: from about 10 µs up to 1 s. Pick a frame rate that is not a multiple of 100 Hz (for
  example 54 fps rather than 50). Otherwise every frame sees the same phase and only one switching
  direction.

## Serial commands (115200 baud)

| command | does |
|---|---|
| `U <unix>[.f]`, `T hh:mm:ss[.f]`, `D yyyy-mm-dd` | set the time (not under GPS lock) |
| `N` | NTP sync over WiFi (with `secrets.h`; not under GPS lock) |
| `Q` | print the clock's UTC at the command, in µs since 1970 (`Q 1798...`) |
| `R` / `A` / `O` | run the clock face / all LEDs on (gaps stay dark) / all off |
| `G 0..31` | global brightness (SK9822 current) |
| `C <part> <colour>` | colour: part `0`-`3` fast decade, `F` fast REF, `S` / `M` / `H` seconds / minutes / hours, `T` all three, `R` slow ON, `X` FIX, `*` all; colour from `r` `g` `b` (combined, e.g. `rg` = yellow) or `w` |
| `L` | print the layout |
| `X` | self test (one LED change per step and per field, all codes distinct) |
| `?` | help |

Status line, once per second:

```
2026-12-24 16:38:54.3 UTC  run  ntp  fix 0  steps 10000  late max 0 us (at .xxxxxx) >2 us 0
    spi start 10..11 us  resync 0  [rate +x.xxx ppm  pps resid x us]  cpu 240 MHz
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
