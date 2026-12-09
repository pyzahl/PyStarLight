# Double-star events: reporting conventions to clarify

Started 2026-12-07, from Fringilla 2025-01-16 (CZ-Data, Carsten Ziolek: nested D1 D2 R2 R1, his
PyOTE reports A = outer chord, B = inner chord). The labelling itself is in `doublestar.py`; the
open points are how to *report* a double star.

## Settled

- **Figures, event.json:** stars numbered in time, star 1 = the first to disappear (D1 before D2);
  each star's share of the light says which is brighter (owner, 2026-12-06).
- **IOTA-ES form codes:** the second star's event is written with lower-case `d` / `r`, the main
  star's with `D` / `R` (form: "D=Main Star d=second Star G=satellite main star g=satellite 2nd
  star"; owner noted it in the PySyzygos form 2026-12-07).
- **Tangra JSON report:** one `reportData.events[]` entry per star, `secondStar: true` on the
  second star's (json_report.py, from `step_fit.events[].star`).

## To clarify

1. **"Second star" = which?** The faint companion (catalogue B, "main" = primary A) or the second
   to disappear in time? We set it on star 2 in time. If it is the catalogue's B: follow the
   shares (fainter = second) when they clearly differ, time order only for a near-equal pair, or
   the catalogue when hints give it. Same question for the IOTA-ES `d` / `r` codes.
2. **Tangra JSON spec text** (H. Pavlov, http://www.hristopavlov.net/json-report-format.md):
   unreachable 2026-12-07 (connection reset). Re-read for: the meaning of `secondStar`; a
   satellite / second body (form codes G / g, B / b): is there a field, or only `secondStar`?;
   order of the events (main first?); an event with only a D or only an R (at the recording's
   start or end); any field for duplicity (delta mag, separation, PA).
3. **IOTA / Occult guidance on double stars** (D. Herald's Occult, IOTA-ES): how chords of a double
   are reduced; whether a near-equal pair may be reported with either pairing (D1-R1 vs D1-R2)
   and how the ambiguity is stated (comment? both solutions?).
4. **IOTA-ES text report** (`iotaes.py`, `<movie>.report.txt`): the 2.04 form has one `#D:` and one
   `#R:` line; the second star's event is not written. PySyzygos reads its own `#MoreEvents:`
   lines; is there a standard place in the form, or only the comments?
5. **PySyzygos Observation Manager** (`obsreport.py`, the "More events" lines from event.json):
   done 2026-12-07: `d` / `r` from `events[].star == 2` (test in `tests/test_obsreport.py`); the main
   event is the first in event.json (star 1's).
6. **Main event** for the reports and the prediction comparison: star 1's (first in time) now.
   The primary's (brighter / catalogue A) instead, if item 1 says so.
7. **Hints from catalogues** (WDS, Gaia DR3 non-single stars, Gaia DR4 when out): not fetched yet;
   `<movie>.double.json` by hand only. Would also answer item 1 (which star is A).
8. **The order as a config option** (owner, 2026-12-08, to do): the D1 D2 ... order as a hint, an override
   or a full manual definition also in the TOML config (settings editor), not only per recording in
   `<movie>.double.json`. With a **mode option** beside the order: "hint" (the order only weights the
   automatic labelling: it wins a near-equal case, the light levels still win a clear one, and the
   result names both), "override" (taken as given, as the `order` in `<movie>.double.json` today);
   default off / auto. Open: which wins over which (the per-recording file, likely).
