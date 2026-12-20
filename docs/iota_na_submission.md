# IOTA North America: submitting an observation to the IOTA Hub

Source: *IOTA-NA Instructions for Data Submission*, revision 20260717c (Steve Conard, IOTA-NA board),
the NA Report Form `NorthAmerica_AstReportForm.xlsx` version 5.6.12. This file keeps the rules that
PyStarLight's output has to follow, and says where PyStarLight follows them (`src/pystarlight/iotana.py`,
written by the viewer with every result). When a new revision of the instructions comes out, update this
file first, then the code.

**The report file: Tangra's JSON report replaces the .xlsx.** The instructions of revision 20260717c still
name the NA Report Form (`.xlsx`), but the Hub reads the JSON report that Tangra 4 writes (format version 1,
H. Pavlov's spec), and it is the better report (owner, 2026-12-19). PyStarLight writes it
(`json_report.py`, `<movie>.report.json`) and puts it into the package as `<base>.json`. The xlsx rules below
still say which values the report needs and how to write them.

Contacts: North American Coordinator report@asteroidoccultation.com; author of the instructions
astro@ptd.net. Upload: https://iota-hub.com (within **two weeks** of the event).

## What to submit

| observation | OWC status | Hub upload |
|---|---|---|
| no observation | yes | nothing |
| negative ("miss") | yes | NA Report Form + CSV (a "lone" negative, no positive anywhere: optional, accepted) |
| positive or unsure | yes | NA Report Form + CSV + **PyOTE log** (or R-OTE) |
| single-point (1-3 frames) | yes | very rarely accepted: check PyOTE Noise Analysis / Detectability and AOTA first |
| double star, moon, graze, multiple D/R, very low DNR | yes | contact the NA Coordinator **before** submitting |

Optional: the target and composite light-curve image, a notes file for anything out of the ordinary, a GPS
log (QHY174M-GPS), flash-tag details. Not wanted any more: VizieR files (the reviewer makes them, since
April 2026).

## File names

    YYYYMMDD_<asteroid number>_<asteroid name>_<observer's last name>_POS|NEG[-X].<ext>

- month and day with leading zeros; asteroid number without leading zeros;
- a year + half-month name: underscore in the file name (`2000_YP70`), **space in the form** (`2000 YP70`);
- last name in normal capitalisation; `POS` or `NEG`;
- `-X` (1, 2, 3 ...) only when one observer ran several stations, on every file of that station.

| file | name |
|---|---|
| report | `<base>.json` (Tangra JSON report; the NA Report Form `<base>.xlsx` before) |
| light curve | `<base>.csv` |
| PyOTE log | `<base>_pyote_log.txt` |
| light-curve image | `<base>_Light-curve-Target-and-Composite.png` |
| notes | `<base>_Notes.txt` |

## The CSV (section 11)

- Made by PyMovie, Tangra, LiMovie or AstroImageJ (PyStarLight writes PyMovie's layout; first line names
  PyMovie, so PyOTE reads it).
- Complete: target, background and comparison signals and **all times**; no missing fields, no dropouts, no
  extra line feeds. PyOTE, AOTE and Occult must read it with no help.
- After any processing the observer did (binning, normalisation), the CSV is the one saved after it.
- Apertures clearly labelled: "Target", "Tracking", "Comparison", "Flash", "No-Star". Target first.
- **At most 4 light curves** in the submitted CSV (AOTA's limit), target and comparisons first; a bigger CSV
  may come along as an extra, with a text file saying what was done.
- A flash tagger used to correct times: give the flash times (a text file, or briefly in the comments).
- The header (aperture, mask) must match the PyOTE log's: both from the same run.

## The PyOTE log (section 10)

Only the reported solution, ideally the only or at least the last run in the log (each run in the same
folder appends). One folder per run keeps it clean.

## The NA Report Form (section 8)

- Pull-down fields: choose, never type. All grey fields filled except "Other detector related info",
  "Magnification", "Other conditions"; yellow optional except the accuracies; green computed.
- Asteroid number, name and the star as OWC / OWD / ASTRID give them; leading zeros kept; do not convert the
  star to another catalogue. Gaia stars: drop the "J" of the number; catalogue format
  "G-coords hhmmss.s?ddmmss" (a "G" prefix stays).
- Observers: one: first and last name; several: `J Dunham/D Dunham` (first initial, last name, `/`, no spaces).
- Observing location: nearest town, comma, two-letter state / province in capitals; **no country**.
- Latitude, longitude with N/S, E/W; elevation checked against Google Earth; datum WGS84; units of elevation
  and aperture as selected.
- ASTRID RAVF analysed: video format **ADVS**.
- Not an analog (NTSC / PAL) camera: exposure and gain in "Other detector related info".
- OTE used: the software that extracted the data; "Other" -> name it in the comments. Detector "other" with
  PyOTE may give `#N/A` corrected times: then OTE "Other-Specify in Comment".
- D and R accuracies for each time, not the duration: 2 sigma (95 %) at least, preferably also 1 sigma (68.3 %)
  and 3 sigma (99.7 %).
- Corrected times: right for camera and exposure; **equal to the observed** for ASTRID and QHY174M-GPS.
- Observing start / stop: the first and last frame of the CSV.
- Additional comments: minimal (the predicted magnitude drop belongs there; not the measured drop or noise
  distance).
- Camera, GPS time source and exposure matter most; not in the pull-down: "other" and the comments.

Appendix A of the instructions has a checklist (ASTRID example); `_form-entries.txt` follows it.

## What PyStarLight writes

With `[output] iota_na_package = true` (default) the viewer writes, with every result, into
`<movie folder>/<base>/`:

| file | rule it meets |
|---|---|
| `<base>.json` | the report (Tangra's JSON report format, `json_report.py`): what the Hub reads in place of the xlsx |
| `<base>.csv` | PyMovie layout, Target + Comparison1..3 (the references), raw signals, at most 4 curves, every row timed; original aperture names in the header |
| `<base>_normalized.csv` | the Target as PyStarLight's step fit saw it (divided by the reference ensemble, cloud corrected when on, in target counts): the "CSV after processing" when PyStarLight's D/R are reported |
| `<base>_Light-curve-Target-and-Composite.png` | the result figure (`-summary-mag`) |
| `<base>_Notes.txt` | software and processing, references left out of the CSV, time-stamp reference, flash tag, double-star labels |
| `<base>_flash-tag.txt` | a recording made by `pystarlight retime`: every GPS LED flash, its offset and error |
| `<base>_PyStarLight_log.txt` | PyStarLight's own analysis log (optional attachment; it is not a PyOTE log) |
| `<base>_form-entries.txt` | **not for upload**: the report's fields with the values PyStarLight knows (as the NA Report Form names them), the checks that failed, the file list |

Settings: `[observer] nearest_town` ("Town, ST"), `[output] iota_na_station` (the `-X`).

Left to the observer:
- checking and completing the report (`<base>.json`: weather, visibility, location town ...; the xlsx
  only where it is still asked for);
- for a positive, PyOTE on `<base>.csv` and its log as `<base>_pyote_log.txt` (only PyOTE writes it);
- the status on OccultWatcher Cloud;
- contacting the coordinator first for double stars, moons, grazes and single-point events.

Our D/R times are mid-exposure from the step fit with the exposure modelled. A known camera delay that is
not in the stamps is subtracted in the "corrected" entries; for GPS-stamped digital cameras corrected =
observed.
