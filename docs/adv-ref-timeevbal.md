# ADV frame time → the time base of D / R

How the time of ADV frame *n* becomes the time PyStarLight's step fit works on and reports D / R in.
This covers the time reference only (which instant, which clock), not the fit itself.
Worked example: (476) Hedwig, C. Ziolek, DVTI+CAM, DvtiCamControl 5.9.0, 1000 ms exposures
(`CZ-Data/20260919_(476)_Hedwig/20260919_185559_816x620_G24dB_1000ms.adv`).

## Summary

```
ADV frame n  (written by the recorder, e.g. DvtiCamControl)
  UtcMidExposureTimestamp   ns since 2010-01-01 UTC     18:55:59.402 000 000   <- mid-exposure
  Exposure                  ns                          1 000 000 000
  (StartTicks / EndTicks    18:55:58.902 / 18:55:59.902, not used)
        │
        │ 1. Adv2 (Adv2File.py):  start = mid - Exposure // 2,  floored to µs
        ▼
  DateString '2026-09-19',  StartOfExposureTimestampString '[18:55:58.902000]'
        │
        │ 2. movie.AdvReader.read(n): Frame(date, time='18:55:58.902000')  (start of exposure)
        │    AdvReader.__init__: metadata EXPOSURE-S = frame 0's Exposure / 1e9 = 1.0
        ▼
  LightCurves rows: date, time (start)  ──►  <movie>.csv / .pystarlight.csv  timeInfo [18:55:58.902000]
        │                                     (written as read: START of exposure)
        │ 3. station.time_reference: ADV -> 'start'
        │    station.mid_exposure_shift_s: +EXPOSURE-S / 2 = +0.5 s
        │    viewer.set_time_base: lc.time_shift_s = 0.5
        ▼
  plot.seconds(lc) = parse_time(time) (+ midnight unwrap) + 0.5
                   = 68158.902 + 0.5 = 68159.402 s since 00:00 UTC of the first frame's date
        │                                     (= Adv2's mid time again)
        │ 4. steps.fit_steps(t, flux): rows centred on t (mid-exposure)
        ▼
  D / R in seconds since midnight  ──►  steps.event_report: date + seconds -> UTC string (0.1 ms)
        │
        │ 5. json_report: minus a known camera delay not already in the stamps
        ▼
  event.json, -summary-mag, report.txt (IOTA-ES), report.json (Tangra): D / R mid-exposure UTC
```

## Step by step

### 0. What the ADV file holds per frame

ADV 2 stores per frame (status / frame info, read by `Adv2.AdvLib`):

| field | Hedwig frame 0 | meaning |
|---|---|---|
| `UtcMidExposureTimestampLo/Hi` | 18:55:59.402 000 000 | UTC mid-exposure, ns since 2010-01-01 00:00 |
| `Exposure` | 1 000 000 000 | exposure, ns |
| `StartTicksLo/Hi` | 18:55:58.902 | start of exposure (recorder's clock) |
| `EndTicksLo/Hi` | 18:55:59.902 | end of exposure |
| status `SystemTime` | 18:55:58.902 | as StartTicks |

The file-level metadata of this recording has `ACQUISITION-DELAY 0.0`, no `TIMESTAMP-REFERENCE`, no
`EXPOSURE-S`, no time source.

The DVTI camera also burns the times into the image, at the bottom:
`20260919+18:55:58.902-59.903 66008+0000 …`. That is the exposure as start-end (~1 s); its centre is
18:55:59.40. PyStarLight never reads this overlay for ADV (step 6).

### 1. Adv2 makes the start-of-exposure string

`Adv2File._getGenericImageAndStatusData` (Adv2 1.2.0, the package PyMovie uses as well):

```python
datetime64 = UtcMidExposureTimestampLo + (UtcMidExposureTimestampHi << 32)
datetime64 -= Exposure // 2                      # "Adjust from mid exposure to start-exposure"
usecs = datetime64 // 1000                       # floored to µs
ts = datetime(2010, 1, 1) + timedelta(microseconds=usecs)
DateString = 'YYYY-MM-DD'
StartOfExposureTimestampString = '[hh:mm:ss.ffffff]'
```

* The string comes from the **mid** time minus half the **frame's own** exposure, not from
  StartTicks. (For DVTI they agree: StartTicks = mid − 0.5 s.)
* Date and time are those of the start of the exposure.
* Adv2's check for a missing time stamp (`if timedelta == 0`) never fires: a frame without a
  time stamp comes out as 2010-01-01 00:00. `AdvReader` catches this itself (step 2).

### 2. PyStarLight's reader: `movie.AdvReader`

* `read(n)` returns `Frame(index, image, date=DateString, time=StartOfExposureTimestampString
  without the brackets)`. A frame whose `UtcMidExposureTimestamp` is 0 gets no date / time (NaN later).
* `__init__` puts frame 0's `Exposure` (s) into the metadata as `EXPOSURE-S`, unless the file
  already has one. This is the length used for the shift in step 3.
* Both analysis modes take `fr.date`, `fr.time` per row unchanged (`globaltrack.analyze_global`,
  `pipeline.analyze`). That is why the CSV `timeInfo` is the start of exposure, in our files as in
  PyMovie's (same Adv2 call): `[18:55:58.902000]` for frame 0.

### 3. Time base: where the stamp sits in the exposure

When a run finishes, `viewer.set_time_base(lc)`:

1. `station.station_of(metadata, 'ADV')['timing']`:
   * `timestamp_reference` from `station.time_reference`: the recording's `TIMESTAMP-REFERENCE` if
     it has one, else by format; for ADV / AAV **'start'** ("ADV: start of exposure as read (the
     file stores mid-exposure)").
   * `exposure_s` = `EXPOSURE-S` (step 2), else `INSTRUMENT-SHUTTER` (ns).
   * `camera_delay_s`: `CAMERA-DELAY-S`, or for ADV `ACQUISITION-DELAY` when it is 0 (unit not
     documented, so a non-zero value is only recorded raw and not applied).
2. `station.mid_exposure_shift_s(timing, frame_interval)`: +exposure/2 for 'start', −exposure/2
   for 'end', 0 for 'middle' or 'unknown'. Without a recorded exposure, the median frame interval
   is used instead.
3. `lc.time_shift_s` = that shift (Hedwig: +0.5000 s, Fringilla 75 ms: +0.0375 s). It is written to
   `event.json` `step_fit.time_base` (`timestamp_reference`, `shift_to_mid_exposure_s`, `time_shift`).

Net effect for ADV: Adv2 subtracted half the exposure, and PyStarLight adds it back, giving the file's
UtcMidExposure time again. The only differences possible:

* **µs flooring** in step 1 (≤ 1 µs).
* **Exposure changed during the recording:** Adv2 uses each frame's exposure, the shift uses
  frame 0's.

### 4. Seconds for the fit: `plot.seconds(lc)`

```
t = unwrap_midnight(parse_times(lc.time)) + lc.time_shift_s
```

* `parse_time`: 'hh:mm:ss.ffffff' → seconds since 00:00 UTC. PyMovie's unreadable marker
  `00:00:00.0000` gives NaN.
* `unwrap_midnight`: +86400 s after each backward jump of more than 12 h (a recording across
  midnight UTC).
* Hedwig frame 0: 68158.902 + 0.5 = **68159.402** s.

The step fit (`steps.fit_steps(t, flux)`) and every figure (axes "Mid-exposure time from …",
D / R close-ups) use these `t`. The fit models each row as one exposure (box of the frame interval)
centred on `t`.

### 5. Back to UTC, the reports

* `steps.event_report(fit, date, …)`: `date` is the first row's `DateString` (here 2026-09-19).
  UTC = date 00:00 + seconds, written to 0.1 ms (`…T18:56:17.6535Z`). The times are mid-exposure,
  in `event.json` `step_fit.transitions[].utc` and `events[].D_utc / R_utc`.
* The figures and the IOTA-ES `report.txt` use these times.
* `json_report.build` (Tangra JSON `report.json`): subtracts a known camera delay that is not
  already in the stamps (`delay_handling`). Possible results in `timing.instrumentalDelays`:
  * `Unknown` (nothing recorded): nothing subtracted;
  * `NotRequired` (0, as here: `ACQUISITION-DELAY 0.0`): nothing subtracted;
  * `AppliedToLightCurve`: already in the stamps, nothing subtracted;
  * `AcquisitionDelayApplied`: the delay is subtracted here.

### 6. OCR: not used for ADV

`timestamps/ocr.py` + `vti.py` (PyMovie's VTI OCR) are for analog video with a time inserter
(AVI). They run only through `pipeline.analyze(..., vti=VtiReader(...))`, a library call. The viewer
and the CLI never OCR an ADV; the DVTI overlay is ignored. Its start-end stamps agree with
the file's fields (step 0).

## Where the convention differs per output

| output | time of frame *n* |
|---|---|
| `<movie>.csv`, `<movie>.pystarlight.csv` (`timeInfo`) | start of exposure, as Adv2 gives it (PyMovie's CSVs alike) |
| viewer line "frame i / N UTC …" | start of exposure (the frame's stamp) |
| figures, step fit, diffraction fit | mid-exposure (stamp + `time_shift_s`) |
| `event.json`, `report.txt`, `report.json`, Tangra `.lc` | mid-exposure (`report.json`: minus a known delay) |

So anything that reads our or PyMovie's CSV of an ADV gets **start** stamps. It must add half the
exposure to treat them as mid-exposure. SORA's `LightCurve` takes the times as mid-exposure; fed the
raw `timeInfo`, it came out 0.5 s early on Hedwig (`docs/ideas/hedwig_timing_comparison.md`).

## Hedwig numbers, end to end

| step | frame 0 | D (frame 18 / 19) |
|---|---|---|
| ADV UtcMidExposure | 18:55:59.402 | — |
| Adv2 start string / CSV | 18:55:58.902 | frame 18 18:56:16.903, frame 19 18:56:17.903 |
| + 0.5 s (fit time) | 18:55:59.402 | frame 18 centred on 18:56:17.403 |
| step fit D | — | 18:56:17.654 ± 0.577 s (inside frame 18: 16.903 – 17.903) |
| figure axis | "Mid-exposure time from 2026-09-19 18:55:59.402 UTC", D at x = 18.25 | |

## What is assumed, not checked

* The recorder's UtcMidExposure is the true middle of the light collection. Nothing in the file
  can check that: DvtiCamControl sets `ACQUISITION-DELAY 0.0` and the overlay agrees with the fields.
  Only a timing test of the camera (LED / GPS-PPS flash) would.
* The exposure is constant over the recording (the shift uses frame 0's).
