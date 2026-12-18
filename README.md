# PyStarLight <img src="src/pystarlight/pystarlight_logo.svg" alt="" width="96" align="right">

**Occultation light curves from start to finish:** record GPS-timed video at the telescope,
check it, measure the stars and time the event. Name the target (a star or the asteroid) and
the rest can run on its own: plate solve, reference stars, photometry, tracking, up to the
disappearance and reappearance times with their errors. Or place the apertures by hand. The
light curve also opens directly in [PyOTE](https://github.com/bob-anderson-ok/py-ote), for the
classic, more hands-on analysis.

PyStarLight is a Python library with one command on top of it, `pystarlight`, and three
programs behind it:

- **`pystarlight analyze`, the analysis** (PyStarLight 1.4.0). It opens a recording in any
  common format and plate-solves the field (online or offline). It finds the target by name
  (Gaia DR3, UCAC4, TYC, SIMBAD) or as the star on an asteroid's path (JPL Horizons, e.g.
  `(476) Hedwig`), even when the star is too faint to see. **Auto ap** (or `--auto`, also
  without a window: `--batch`) places target and well-spread, unsaturated reference stars;
  or you mark target, reference and check stars yourself. Then Run. The tracking follows
  wind-shake, drift and field rotation, with the target interpolated through the event; the
  photometry (optimal extraction or circular apertures) is chosen per recording by the
  reference stars' scatter, and the event times refer to mid-exposure. The output is:
  - a light curve in PyMovie's CSV layout, ready for PyOTE;
  - summary figures in flux and catalogue magnitudes;
  - an **automatic step fit** that gives each disappearance and reappearance time, with a
    1 sigma error;
  - magnitude histograms;
  - an `event.json` with every detail of the event, which can go straight to PySyzygos'
    observation report;
  - the report as **Tangra's JSON report** (`<movie>.report.json`, the file IOTA Hub takes) with
    PyStarLight's own analysis log (`<movie>.analysis-log.txt`), and a draft **IOTA-ES report
    form** (`<movie>.report.txt`);
  - optionally a **Tangra `.lc` file** (config `[output] tangra_lc`): target and up to three
    reference / check stars with the 35×35 pixel box around each in every frame, so Tangra 3
    opens it without the video and can re-measure the light curve; and a compressed copy of the
    movie (`[output] movie`: H.264 `.mp4` to look at, with the target marked and its light curve
    running below, or lossless 16-bit FFV1 `.mkv`).
- **`pystarlight camera`, capture on a Raspberry Pi 5 (experimental)** (camera 1.5.1). It
  records frames GPS-triggered and stamped in UTC (VEYE MIPI and Aravis cameras, u-blox GPS)
  to RAVF or SER; ZWO ASI cameras and any `/dev/video` device (e.g. an analog grabber)
  free-run with the computer's time stamps. It has a live stack and plate solve, a mount
  panel (INDI: goto, solve & sync, centring), polar alignment by plate solves with a live arrow
  for the Alt / Az knobs, a DSLR or mirrorless camera as a second photo camera (gphoto2:
  RAW + FITS with the Bayer pattern, colour live view, timed photo programs such as an
  eclipse's, SoFiMagic-compatible), a focuser window (e.g. ZWO EAF) with a live focus curve and a star lock that holds reference stars by
  guide pulses and plots the target's flux live. Every recording carries the station and
  equipment data, the GPS position and (RAVF) the target. Tonight's events can be loaded from a
  [PySyzygos](https://github.com/pyzahl/PySyzygos) favorites server: target star, asteroid
  and the recording window are filled in for you.
- **`pystarlight player`, a player that knows about time** (player 1.1.0). Unlike a normal
  video player it shows each frame's UTC and GPS status, checks the time stamps (dropped,
  duplicated and irregular frames), and stacks and plate-solves a frame range.

The camera and the player have version numbers of their own, as they are installed on the Pi
apart from the analysis. Each window title shows its version, and `pystarlight --version`,
`pystarlight camera --version` and `pystarlight player --version` print them. Changes: the
[CHANGELOG](CHANGELOG.md).

The processing is derived from [PyMovie](https://github.com/bob-anderson-ok/pymovie) 4.2.8 by
Bob Anderson. There are two analysis modes:

- **PyMovie mode** (`analyze()`) reproduces PyMovie's numbers bit for bit, and the tests run
  PyMovie's own code to check this;
- **global mode** (`analyze_global()`, the viewer's default) is new. It uses peak fits, one
  weighted rigid transform for all stars, interpolates the target through the event, and
  measures with Naylor's optimal extraction or sub-pixel circular apertures (`auto`: both,
  the one with the lower reference scatter is kept). On a faint star it
  gives about a quarter of PyMovie's normalised scatter (23.5 % → 6.4 % on a 94 s ASTRID
  recording).

**User manual:** [docs/manual](docs/manual) (LaTeX; `make` there builds `pystarlight_manual.pdf`):
a night from setting up the telescope to the report, with screenshots.

The methods step by step (alignment, astrometry, G scale, Naylor extraction, step fit), as
slides with the formulas the code uses: [docs/math](docs/math) (LaTeX source; `make` there
builds `pystarlight_math.pdf`). The PDF is attached to each
[GitHub release](https://github.com/pyzahl/PyStarLight/releases).

Diffraction at the shadow edges, the star's size and double stars: [docs/diffraction.md](docs/diffraction.md). For
fun, the same model applied to a satellite: [What if a Starlink satellite occults a star?](docs/starlink_occultation.md)
(0.4 to 4 ms, almost total for every star, full Fresnel fringes, and nearly invisible in a 30 fps video).

Supported recordings: RAVF (ASTRID), SER, ADV/AAV, AVI/MOV, FITS folders. Timestamps come from
the file or are read from a VTI overlay. MIT licence.

## Contents

- [Install](#install)
  - [Windows](#windows)
  - [Linux, macOS and the Raspberry Pi](#linux-macos-and-the-raspberry-pi)
  - [Check the installation](#check-the-installation)
  - [Extras](#extras)
- [The tools](#the-tools)
- [Getting started](#getting-started)
  - [1. Configure (once)](#1-configure-once)
  - [2. Mark the stars](#2-mark-the-stars)
  - [Fully automatic (`--auto`)](#fully-automatic---auto)
  - [3. Run](#3-run)
  - [Event timing: the automatic step fit](#event-timing-the-automatic-step-fit)
  - [4. Open in PyOTE](#4-open-in-pyote)
  - [Same thing from Python](#same-thing-from-python)
- [Example](#example)
  - [Analog video with a VTI](#analog-video-with-a-vti)
  - [Dark / flat calibration](#dark--flat-calibration)
  - [Figures](#figures)
  - [Locate the target](#locate-the-target)
- [Package layout](#package-layout)
- [Things to know](#things-to-know)
- [References](#references)
- [Licence](#licence)

## Install

Pick your system:

- **Windows:** [one file, double-click](#windows): no Python, no git, no command line.
- **Linux, macOS, the Raspberry Pi:** [from source with uv](#linux-macos-and-the-raspberry-pi), four
  steps.
- The capture program for the Raspberry Pi 5 (`pystarlight camera`, GPS timing): [CAPTURE.md](CAPTURE.md).

Then [check the installation](#check-the-installation) and, for offline plate solving, install
[ASTAP or astrometry.net](#optional-offline-plate-solving-astap-or-a-local-astrometrynet).

### Windows

Download **[PyStarLight-Setup.cmd](https://github.com/pyzahl/PyStarLight/releases/latest/download/PyStarLight-Setup.cmd)**
from the latest release and double-click it. Windows asks once whether to run a downloaded file:
click **Run**.

- **For your user:** no administrator rights, no Python, no git needed. It brings its own copy of
  [uv](https://docs.astral.sh/uv/) and a Python with Tk, then PyStarLight with the package
  versions it was tested with (extra `desktop`). It goes into `%LOCALAPPDATA%\PyStarLight` and
  changes neither PATH nor other Python installations.
- **Start menu folder PyStarLight:** Analyze, Player, Camera, Settings, Check installation, Logs,
  Update PyStarLight, Update from GitHub (main), Install ASTAP (plate solver), Uninstall PyStarLight.
- **Desktop icons:** Analyze, Player, Camera.
- **Open with:** `.ravf` `.ser` `.adv` `.aav` open in the player when double-clicked, if no other
  program owns them. The player and the analyzer are also offered under *Open with* (`.avi` too).
- **No console windows:** the programs keep their output in `%LOCALAPPDATA%\PyStarLight\logs`.
  If one cannot start, a message box says why.
- **Settings:** Start menu → *Settings* opens `%APPDATA%\pystarlight\config.toml` in the
  settings editor (`pystarlight settings`): every key with its help text, defaults from the template.
- **Update:** run the file again, or *Update PyStarLight*. Between releases *Update from GitHub
  (main)* (or `PyStarLight-Setup.cmd -Version main`, also a branch or a commit id) installs the
  current source from GitHub, built on the machine. **Uninstall:** *Uninstall PyStarLight*.
  It keeps your settings (`-Purge` removes them too). Close the PyStarLight programs first: Windows
  does not let a running program's files be replaced; the setup says so and offers to end them.
- **Plate solving** offline: **ASTAP** and its **D80** star database (www.hnsky.org, free, not part of
  PyStarLight). The setup checks for them and, if missing, offers to download and install both
  (1.2 GB; their installers ask for administrator permission). Later: Start menu → PyStarLight →
  *Install ASTAP (plate solver)*
  ([details](#optional-offline-plate-solving-astap-or-a-local-astrometrynet)); PyStarLight finds
  them. Otherwise solving goes online, to nova.astrometry.net: put your free API key into
  *Settings* (`[astrometry] api_key`).
  - **By hand** (the two official downloads that hnsky.org links to; run both, keep the suggested
    folder `C:\Program Files\astap`):
    1. the program: [astap_setup.exe](https://sourceforge.net/projects/astap-program/files/windows_installer/astap_setup.exe/download)
       (6 MB)
    2. the star database **D80**: [d80_star_database.exe](https://sourceforge.net/projects/astap-program/files/star_databases/d80_star_database.exe/download)
       (1.2 GB). The program alone cannot solve anything: *Check installation* then says "ASTAP
       found but no star database".
- **The camera on Windows:** for a ZWO ASI camera with ZWO's Windows driver (`ASICamera2.dll` on
  PATH, or `ZWO_ASI_LIB`); the Raspberry Pi is the tested capture setup.

**Windows from source (developers).**
1. Install the prerequisites:
   - Python from [python.org](https://www.python.org/downloads/windows/): keep **"tcl/tk and
     IDLE"** ticked and tick **"Add python.exe to PATH"**;
   - git from [git-scm.com](https://git-scm.com/download/win);
   - uv: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`, then
     open a new terminal.
2. Run, in PowerShell:

   ```powershell
   git clone https://github.com/pyzahl/PyStarLight.git
   cd PyStarLight
   .\install.cmd                           # first time: extras all + camera; later: update
   uv run pystarlight
   ```

`install.cmd` takes the same options as `./install.sh` below.

### Linux, macOS and the Raspberry Pi

PyStarLight runs with Python 3.10 or newer. These steps install the analysis
(`pystarlight analyze`) and the player (`pystarlight player`); on the Pi also the capture program
([CAPTURE.md](CAPTURE.md)).

**The one thing people miss: the viewer needs Tk** (Python's `tkinter`) for its window and file
dialog. Most Linux distributions ship it as a separate package, so install it first (step 1).
Without it the viewer stops at start and says what to install. **The player needs Qt**
(PySide6 or PyQt5), which the viewer does not: `--extra camera` in step 3 brings PySide6.
Without Qt the player stops at start and says what to install.

#### 1. Prerequisites (once)

**Linux**

```bash
sudo apt install git python3 python3-venv python3-tk      # Debian, Ubuntu, Raspberry Pi OS, Mint
sudo dnf install git python3 python3-tkinter              # Fedora
sudo pacman -S git python tk                              # Arch, Manjaro
```

Qt for the player comes from step 3 (`--extra camera`, PySide6 wheels). The distribution's
PyQt5 (`sudo apt install python3-pyqt5`, `dnf install python3-qt5`, `pacman -S python-pyqt5`)
serves only the system Python, not the uv / venv environment; it is what the Raspberry Pi's
capture setup uses ([CAPTURE.md](CAPTURE.md)).

**macOS**

- Python from [python.org](https://www.python.org/downloads/macos/) includes Tk; nothing else
  is needed. With Homebrew's Python, add Tk: `brew install python-tk` (for the same version as
  `python3 --version`, e.g. `brew install python-tk@3.12`).
- git: `xcode-select --install` (the command line tools).
- Apple Silicon (M1 and later): the ADV/AAV reader's wheel (`Adv2`) ships an Intel-only
  library. Build it once after step 3 with `sh scripts/build_advcore.sh`, and again whenever
  Adv2 is reinstalled.
- Qt for the player: nothing to do beforehand, `--extra camera` in step 3 installs PySide6
  (Intel and Apple Silicon). Not Homebrew's `pyqt@5`: it belongs to Homebrew's Python only.

**Both, recommended:** an offline plate solver, ASTAP or astrometry.net:
[Optional: offline plate solving](#optional-offline-plate-solving-astap-or-a-local-astrometrynet).

**Or let uv bring its own Python**, on Linux and macOS: uv's Python builds include Tk. uv
otherwise takes the system's Python when it finds one (on Linux usually without Tk). Add
`--python-preference only-managed` to `uv sync` in step 3. An environment already built on the
system's Python is not switched by that (nor by `uv python install`): rebuild it, in the
PyStarLight folder, with `rm -rf .venv && uv sync --python-preference only-managed --extra all`.
When Tk is missing, the viewer says which Python it runs on and which of the two fixes applies.

#### 2. Install uv

[uv](https://docs.astral.sh/uv/) sets up the environment and runs the programs.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Open a new terminal afterwards, so that `uv` is found.

#### 3. Get PyStarLight

```bash
git clone https://github.com/pyzahl/PyStarLight.git
cd PyStarLight
./install.sh                            # first time: extras all + camera
uv run pystarlight                      # analyze: opens a file dialog, pick a recording
uv run pystarlight player               # the player, also with a file dialog
```

The installer (`scripts/install.py`, run by uv, so it works even when `.venv` is broken):
1. `git pull --ff-only`. If that fails (offline, local commits), it goes on with the version you have.
   If the pull changed the installer, it runs the new one.
2. Checks the system before anything is built: whether the Python for `.venv` has Tk (if not, it
   switches to uv's own Python, which has Tk), and for `aravis` the build packages (it prints the
   `apt` / `dnf` / `pacman` line).
3. `uv sync --locked` with **the extras you chose, remembered** in `.pystarlight-install.json`
   (git-ignored). This matters because a plain `uv sync` removes every extra it is not given.
4. Apple Silicon: builds Adv2's native library if it does not load.
5. `pystarlight doctor`: checks every part and prints a `fix:` line for anything missing.

```bash
./install.sh all camera aravis          # choose the extras (here: the Pi's), remembered
./install.sh                            # update later: same extras
./install.sh --no-pull                  # sync only
./install.sh --managed-python           # .venv on uv's own Python (remembered; --system-python undoes)
./install.sh --rebuild                  # delete .venv, build it again
./install.sh --launcher                 # Linux: menu entries + desktop icons (Camera, Player, Analyze; remembered)
./install.sh --camera-args="--gps-pulse-ms 1"   # options the Camera launcher starts with (remembered; with =)
./install.sh --check                    # only the check (= uv run pystarlight doctor)
```

> **To update, run `./install.sh`**. A bare `git pull` + `uv run` installs only the base
> packages: new dependencies of an extra stay missing, and when the Python version changed
> (`.python-version`) uv rebuilds `.venv` without any extras, so the camera stops with
> `No module named 'serial'` (or `PySide6`, `gi`). By hand it is `uv sync` with all your extras
> each time, e.g. `uv sync --extra all --extra camera --extra aravis`.

uv uses Python 3.12 (`.python-version`; it downloads it if needed), whatever else is installed: a
brand-new Python (3.15 in 2026-11) has no ready-made wheels of scikit-image and friends yet, so they
would be compiled, which needs a C/C++ compiler. A `.venv` made earlier with another Python: delete it
(`rm -rf .venv`) and run `uv sync` again.

Without uv, plain pip works in a virtual environment (Python 3.10+, with Tk as in step 1):

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[all,camera]"                             # in the cloned folder
pip install "starlight-photometry[all,camera] @ git+https://github.com/pyzahl/PyStarLight"   # or without a clone
pystarlight
```

(Not on PyPI yet; the distribution name will be `starlight-photometry`, import name `pystarlight`.)

#### 4. Start

`uv run pystarlight` (analyze) and `uv run pystarlight player` in the PyStarLight folder; Linux:
`./install.sh --launcher` adds menu entries and desktop icons.

### Check the installation

```bash
uv run pystarlight doctor                # Linux / macOS / the Pi; the installers run it at the end
```

On Windows (setup): Start menu → PyStarLight → **Check installation**.

It lists every part (Python, Tk for the viewer, Qt for the player, the movie readers, Aravis,
ZWO, the offline plate solvers, the Pi's clock helper, the config). Anything missing that your
extras need is marked `MISSING` with a `fix:` line, and the exit code is then 1. Optional parts
are only listed. Either Qt binding works; `PYSTARLIGHT_QT=pyqt5` picks PyQt5 when both are there.

### Extras

| extra | adds | for |
|---|---|---|
| `all` | `plot`, `ravf`, `adv`, `catalog` | the viewer: use this |
| `plot` | matplotlib | the viewer and the figures |
| `ravf` | RAVF reader | ASTRID / PyStarLight capture recordings |
| `adv` | Adv2 | ADV / AAV recordings (DVTI, OccuRec) |
| `catalog` | astroquery | star names from SIMBAD and the VO (offline: PySyzygos' Gaia extract) |
| `camera` | PySide6, pyserial, astroquery | the player (`pystarlight player`, any OS) and the capture program |
| `desktop` | `all` + PySide6 + pyserial | a desktop computer: analysis, player, camera (the Windows setup installs this) |
| `aravis` | PyGObject | GenICam (USB3 / GigE) cameras in the capture program: Linux / Pi only, see [CAPTURE.md](CAPTURE.md) |
| `dslr` | python-gphoto2, rawpy | a DSLR / mirrorless camera beside the video camera (capture program, [CAPTURE.md](CAPTURE.md)) |

Optional, outside Python: **offline plate solving** with ASTAP (Windows, Linux, macOS) or a local
astrometry.net (Linux, macOS):
[below](#optional-offline-plate-solving-astap-or-a-local-astrometrynet). Without either, plate
solves go online to nova.astrometry.net (needs a free API key).

For development: `uv sync --group dev --extra all`, then `uv run pytest` and `uvx ruff check`.

## The tools

One command, `pystarlight`, started with `uv run` from the clone (after `uv sync` with the
extras shown); `pystarlight --help` lists the tools, `pystarlight <tool> --help` their options.
The Windows setup installs all of them; start them from the Start menu, or in a terminal as
`%LOCALAPPDATA%\PyStarLight\bin\pystarlight.exe` (not on PATH).

| command | what | install, start |
|---|---|---|
| `pystarlight analyze FILE` | the analysis: mark target / reference / check stars (or Auto ap, `--auto`), plate-solve, photometry, event timing, `event.json`, export for PyOTE (see [Getting started](#getting-started)) | `uv sync --extra all`<br>`uv run pystarlight analyze FILE` |
| `pystarlight transit FILE` | EXPERIMENTAL: exoplanet transits and other long, shallow dips. A movie opens Analyze's window (same apertures, roles, plate solve, Run); the result is a transit fit (limb-darkened star, circular orbit, exposure averaged, baseline in time + airmass) with mid-transit time in UTC and BJD_TDB, depth, Rp/R\*, b, a/R\*, T14, errors with red noise: `-transit` figure, `.transit.json`. A light-curve file (TESS / Kepler `*_lc.fits` from MAST, or a CSV of time in days, flux, error) is fitted without a window; `--period`, `--fit-period`, `--fit-ld`, `--baseline`. Settings `[transit]` | `uv sync --extra all`<br>`uv run pystarlight transit FILE` |
| `pystarlight player FILE` | play a recording with its time: UTC and GPS status per frame, dropped / irregular frames, stack & plate-solve a frame range | `uv sync --extra all --extra camera`<br>`uv run pystarlight player FILE` |
| `pystarlight camera` | capture on the Raspberry Pi 5: live view, GPS-timed RAVF / SER recording, live stack + plate solve, mount panel and focuser window with focus curve (INDI) | `uv sync --extra all --extra camera --extra aravis`<br>`uv run pystarlight camera` |
| `pystarlight movie FILE` | compressed copy of a recording: H.264 MP4 (asinh stretch, binned 2×2, frame number and UTC burnt in; lossy, to look at) or `--lossless` FFV1 MKV (the recorded 16-bit pixels, ~¼ of raw); `--start/--stop`, `--bin 1` full size; recordings that would end up narrower than `--min-width` (640) are binned less or enlarged; after an analysis `--target` marks the target (open cross + name) and `--curve` adds its light curve below the frame with a time cursor, step fit and D/R, as the player shows them | needs `ffmpeg`<br>`uv run pystarlight movie FILE` |
| `pystarlight config` | the private config: `init`, `path`, `show`, `sites` | `uv run pystarlight config path` |
| `pystarlight settings [FILE]` | the private config in a form editor (Qt): sections on the left, each key with its help (the template's comments), drop-downs, file / folder buttons, changed keys marked, reset to the default, search, the raw text in a second tab; comments and layout kept, `<file>.bak` on the first save; no config yet: Save writes only the keys you changed. Works for any TOML or Python settings file: `python -m pystarlight.confedit FILE [--template DEFAULTS]` | extra `desktop` or `camera`<br>`uv run pystarlight settings` |

`FILE` is any supported recording (`.ravf .ser .adv .aav .avi .mov` or a FITS folder).

- `pystarlight FILE` (a file instead of a tool) analyses it; plain `pystarlight`, and
  `pystarlight player` without a file, open a file dialog.
- `analyse` works as well as `analyze`; `python -m pystarlight` as well as `pystarlight`
  (Windows without the scripts folder on PATH).
- The earlier names stay as commands of their own: `pystarlight-view` (= analyze),
  `pystarlight-player` (and `pystarlight-review`, its name before), `pystarlight-camera`,
  `pystarlight-config`.

The camera and the [player](CAPTURE.md#player) are described in [CAPTURE.md](CAPTURE.md).

## Getting started

### 1. Configure (once)

After the [installation](#install):

```bash
cd PyStarLight
uv run pystarlight config init --here    # private config: ./pystarlight.toml (git-ignored)
```

On Windows (setup): Start menu → PyStarLight → **Settings** creates and opens
`%APPDATA%\pystarlight\config.toml`.

Edit the config, as text or in the form editor (`pystarlight settings`). The file is only readable
by you and is never part of the repository.

- **`[observer]`**: your name, email, station and equipment (aperture and focal length in mm).
  On the Pi these are best set in the camera's **Station & equipment** dialog; every recording
  then carries them, including the effective focal length that gives the plate-scale hint.
- **`[fallback_equipment]`**: focal length and pixel size for videos that do not carry their
  optics (other programs' ADV / AVI, a SER without its sidecar, older recordings). Used with a
  warning each time.
- **`[astrometry] api_key`**: your nova.astrometry.net API key, for online plate solving.
- **`pysyzygos_sites`**: PySyzygos' `sites.py` (read as data, never executed). It gives the
  station dialog's first-time defaults and the folder of the local Gaia catalogue.
- `[pysyzygos_observations]` (PySyzygos on another computer, [below](#3-run)) and `[camera]`
  (the Pi camera's recording window, [CAPTURE.md](CAPTURE.md)): only when needed.
- All analysis settings and the aperture roles (names, colours, keys) live there too.

`pystarlight config show` prints it with secrets masked, `pystarlight config sites` lists
PySyzygos' sites, `pystarlight config path` shows which file is used (lookup:
`$PYSTARLIGHT_CONFIG`, `./pystarlight.toml`, the project root's `pystarlight.toml`,
`~/.config/pystarlight/config.toml`).

**Dark / flat ("bright") clips**: set `[calibration] dark` and `flat` (and `flat_dark` if the
flat's exposure differs) to clip files. Each clip is averaged into a master frame (mean, or
median), cached in `~/.cache/pystarlight` and re-stacked only when the clip changes, then applied
to every aperture box. Record them with the same gain and exposure as the observation.

#### Optional: offline plate solving (ASTAP or a local astrometry.net)

With an offline solver installed, the viewer solves every recording as soon as it opens (seconds
with the plate-scale hint). Without one it uploads to nova.astrometry.net on `p`. Two offline
solvers are supported; either one is enough:

- **ASTAP** (www.hnsky.org): Windows, Linux (also the Raspberry Pi) and macOS.
  - Install the program and one **star database**: **D80** (about 1.2 GB) works for all occultation
    fields. Narrow fields **under 0.5°**, common with long focal lengths (e.g. 16′ × 12′ at
    1.2″/px), need it: D20 / D05 start at 0.3° / 0.6°. W08 is for wide fields (camera lenses).
  - ASTAP needs the approximate field size. It comes from the plate scale (the recording's optics,
    or `[fallback_equipment]`). Without it, PyStarLight tries field heights from 0.1° to 5° in
    turn, which takes seconds with a position hint.
  - ASTAP needs a **position hint** (the recording's target, the asteroid), which PyStarLight
    nearly always has; with it, a solve takes seconds. A blind solve (no position) is
    astrometry.net's job. Without a position and without a scale PyStarLight never runs ASTAP:
    on test recordings its search then found false solutions.
  - PyStarLight finds `astap_cli` / `astap` on PATH or in ASTAP's folders (`C:\Program Files\astap`,
    `/opt/astap`, `/usr/share/astap/data`, macOS `/usr/local/opt/astap`). `[astrometry] astap`,
    `astap_db` and `astap_database` override that.
  - **On Windows this is the offline option.**
- **astrometry.net** (`solve-field` + index files): Linux and macOS, see the steps below. It is the
  strongest **blind** solver, for fields with no position hint.

`[astrometry] solver = "auto"` (default) uses the offline solvers that are installed. ASTAP goes
first when the position is roughly known, astrometry.net first for a blind solve, and the other one
takes over if the first fails (ASTAP only with the plate scale then). nova is used only when no
offline solver can solve it. `"astap"`, `"local"`
(astrometry.net) or `"nova"` use only that one. `pystarlight doctor` shows what it found.

The steps for astrometry.net:

1. **Install the solver.** Debian / Ubuntu / Raspberry Pi OS:
   `sudo apt-get install astrometry.net`. macOS (Homebrew): `brew install astrometry-net` (check
   the name with `brew search astrometry`).
2. **Install index files for your field size.** Each index set holds star quads of one size, and
   the solver needs quads of about **¼ to 1× the field width** (it copes down to about 1/10). Work out the
   field width: pixels × plate scale (″/px = 206.265 × pixel µm / focal mm). Debian packages:

   | package | quad size | fields of about | size |
   |---|---|---|---|
   | `astrometry-data-2mass-00` / `-01` | 2′–2.8′ / 2.8′–4′ | **2′–16′: small fields** (long focal length, small ROI) | 14 / 9 GB |
   | `astrometry-data-2mass-02` / `-03` | 4′–5.6′ / 5.6′–8′ | 4′–30′ | |
   | `astrometry-data-2mass-04` … `-07` | 8′–30′ | 8′–2° | |
   | `astrometry-data-2mass-08-19` | 30′–2000′ | 30′ and wider (camera lenses) | |

   Small fields need the small-quad sets (the large downloads); with only wide-quad sets they never solve. Example:
   ASTRID (IMX296, 1456 px) at 343 mm, 2.07″/px: 50′ × 38′ field, quads 12′–50′:
   `-05` … `-07` and `-08-19`. A 1280 px ROI at 2000 mm (0.35″/px, 7.5′): `-00` … `-03`. The packages fetch the files
   at install time into `/usr/share/astrometry` (listed by `add_path` in `/etc/astrometry.cfg`).

   Elsewhere (macOS): download the `index-42xx*.fits` files you need from
   <http://data.astrometry.net/4200/> into a folder and add `add_path /that/folder` to the
   `astrometry.cfg` next to `solve-field` (Homebrew: `$(brew --prefix)/etc/astrometry.cfg`).
   PyStarLight reads that file to see which index files exist. For example, with Homebrew
   (index 42NN = Debian package `-NN`; the larger-quad sets are single files, the smaller ones
   are split into numbered parts, as listed on that page):

   ```bash
   brew install astrometry-net
   mkdir -p ~/astrometry-index && cd ~/astrometry-index
   # 30' and wider quads: index-4208.fits ... index-4219.fits, one file each
   for n in 08 09 10 11 12 13 14 15 16 17 18 19; do
     curl -O "http://data.astrometry.net/4200/index-42$n.fits"
   done
   echo "add_path $HOME/astrometry-index" >> "$(brew --prefix)/etc/astrometry.cfg"
   ```
3. **Give the scale.** It comes from the recording's own optics (focal length and sensor, as
   PyStarLight's camera writes them), else from `[fallback_equipment]` with a warning, or set
   `[astrometry] scale_arcsec`. With the scale known a solve takes seconds, blind it can take
   minutes.
   Small fields show few stars: more stacked frames help (`[astrometry] stack_frames`, default
   16), and an ADV file's own RA/Dec is used as the field centre.
4. **Check:** the viewer's key list says `p plate-solve (offline)` when an offline solver is found.

Measured times and the owner's Raspberry Pi setup (astrometry.net): [CAPTURE.md, Offline plate
solving](CAPTURE.md#offline-plate-solving-local-astrometrynet).

#### Optional: star names offline (PySyzygos' Gaia catalogue)

Stars are named from **PySyzygos'** local Gaia DR3 catalogue when it is on the machine: Tycho-2
or UCAC4 name (as Occult and OWC show them), Gaia DR3 id and G magnitude, offline and in about a
millisecond per star. Without it, names come from SIMBAD (online).

- It needs a **format-2** catalogue with its **`xref`** part (the UCAC4 / Tycho-2 / Hipparcos
  numbers): in PySyzygos, `pysyzygos catalog fetch --dir gaia_dr3_g16 --groups quality,xref`
  (ready-made G ≤ 16 from Zenodo: 78 M stars, core 2.4 GB), or `pysyzygos catalog add xref` /
  `pysyzygos catalog xref` for an existing one. Without `xref` the stars get their Gaia DR3 id.
- **Where it is found:** `[catalog] gaia_dir` in the config, else `$PYSYZYGOS_CATALOG`, else a
  format-2 catalogue folder next to the `sites.py` that `pysyzygos_sites` points to (one with
  `xref` first). Older-format folders (`gaia_dr3_g18` from before PySyzygos 1.3) are skipped.
- It is read with numpy only (memory-mapped); no PySyzygos code is imported or run.
- Gaia leaves out the very brightest stars (G < ~3) and the catalogue stops at its G limit:
  those come from astrometry.net's names (Deneb, ...) or SIMBAD.

### 2. Mark the stars

```bash
uv run pystarlight analyze path/to/recording.ravf     # or just: uv run pystarlight FILE
uv run pystarlight                                    # no file: a file dialog
```

**Open** (or ctrl+o) loads another recording in a new window with the same settings; the
apertures of the current one are not saved on the way (`s` saves them).

The field is **plate-solved** from a median stack of the first frames. With a
[local solver](#optional-offline-plate-solving-astap-or-a-local-astrometrynet) this happens offline
as soon as the movie opens; otherwise press `p` to upload it to nova.astrometry.net in the
background (private upload; nothing is uploaded without `p` or [`--auto`](#fully-automatic---auto)). The result is cached as
`<movie>.wcs.fit` and loaded when the movie is opened again. Burnt-in timestamp rows are blanked
first. Hints: the recording's own RA/Dec (ADV) as the field centre, and the plate scale from the
recording's optics, else `[fallback_equipment]` (not for a recording made more than 20 km from
your `[observer]` station: someone else's optics). **Esc** stops a running solve or star
identification (e.g. without network); **Run** never waits for star names. Once solved, the
cursor readout shows RA/Dec, an N/E compass is drawn, and the line below the status gives the
plate scale, the direction of north and whether the image is mirrored.

The **three brightest stars** are then found in the stack (outside a burnt-in timestamp) and
named: a proper name from astrometry.net where it has one (Deneb, ...); otherwise, **offline**,
from [PySyzygos' local Gaia DR3 catalogue](#optional-star-names-offline-pysyzygos-gaia-catalogue)
when it is on the machine (Tycho-2 or UCAC4 name, Gaia DR3 id, G magnitude, proper motion
applied). Stars it does not have are looked up in SIMBAD online (HD, HIP, TYC, Gaia DR3 IDs, V;
needs the `catalog` extra; a lookup gives up after 20 s and SIMBAD is then skipped for 5
minutes). They are labelled on the image and cached as `<movie>.stars.json`. The stars in your
**target, reference and check apertures** are identified the same way (automatically after the solve and
before each run, `i` to repeat): position refined by a peak fit on the solved frames (the field
drift since then is measured and removed), then name, IDs and V. The results are saved in
`apertures.json`, shown on the aperture labels and zoom views, and written to both CSVs. The zoom views show RA/Dec and,
for those stars, the name. Both CSVs carry the pixel → RA/Dec mapping (scale, north angle,
mirroring, CRVAL/CRPIX/CD), the named stars, and every aperture's RA/Dec; `apertures.json` keeps
RA/Dec too.

**Gaia astrometry check** (with the local catalogue): along with the identification the frame
shown (`i` repeats it on the current frame; the plate solution is moved by the measured drift) is
reduced against Gaia DR3 in the manner of PRAIA ([Assafin et al. 2011](#references)): the measured stars are
paired with Gaia (proper motions to the observation date), a tangent-plane polynomial (4
constants up to 3rd order, as the star count allows) relates them, and outliers are dropped one by
one. All matched stars and the apertures are then **measured** (circle of 2 x the median FWHM,
background from an annulus) and put on the Gaia G scale (zero point from the median of G minus
instrumental, outliers clipped). The line below the status then reads e.g. `frame 200: Gaia O-C
0.63"/0.61" (25 stars), mag scatter 0.25 (24); target 0.84" (0.9 sigma) mag 10.06+-0.06 (G 9.89,
+0.17 = 0.7 sigma of 0.25)`: the residuals of the reference stars, how far the target sits from
its Gaia star, its magnitude, and its difference from G in units of the field's scatter.
**On every frame you step to** (not while playing) all those stars and apertures are measured
again where they are now (field drift by phase correlation; the tracked centres after a run), with
a new zero point (clouds): the aperture labels show `m=` next to the catalogue `G=`, the target's
with error, difference from G and sigma, e.g. `m=13.45±0.08 (+0.75, 2.1σ)`, so it follows a
fading star down (`m=- (no flux)` when nothing is left); the line below the status gives the
frame's zero point and scatter. That
scatter (~0.2 mag on the owner's camera) is mostly colour: the catalogue has G only and the
sensor's band is not Gaia's, so it is no measure of the photometric precision. An
aperture more than 3 sigma off is flagged `OFF - check the star` (a wrong star, a blend or a close
companion). Everything (model, coefficients, each star's O-C, the apertures' RA/Dec with errors)
is saved as `<movie>.astrometry.json`; from the command line:
`python -m pystarlight.wcs.reduce MOVIE`. On the owner's ASTRID recording the Gaia fit cut the
residuals from 0.85" (astrometry.net's WCS) to 0.5" (a quarter pixel) and removed a 0.4" offset.

Each frame's UTC timestamp is shown on top; a short key list is on the right. Left-click a star
to add an aperture (it snaps onto the star), right-click (or Delete / Backspace with the mouse over it) removes one. The **first** aperture
(while there is no target) becomes the **target**, every later one a **reference** (`ref1`,
`ref2`, ...). With the mouse over an aperture, press a key to change its role:

| key | role | what it is for |
|---|---|---|
| `t` | **target** | the star being occulted (exactly one; pressing `t` elsewhere moves it) |
| `r` | **reference** | comparison stars; the target is divided by their (smoothed) sum. Use several, not saturated, similar brightness or brighter |
| `c` | **check** | measured and tracked like a reference but not used for normalisation, to verify the references |
| `k` | **sky** | a star-free patch; the global background when `background = "sky"` |

All keys:

| key / control | action |
|---|---|
| click / right-click, Del | add (snaps onto the star; the first is the target, later ones references) / remove aperture (Delete or Backspace, the Mac's delete key, removes the one under the mouse) |
| `u` | centre the aperture under the mouse on its fitted peak |
| `t` `r` `c` `k` | role of the aperture under the mouse (see above; changeable in the config) |
| `1` / `2` | show the aperture under the mouse in zoom view 1 / 2 (right side, ~4-5×, own contrast). While analysing they update live (~2×/s) with the frame being processed; afterwards they follow the tracked position. Each shows the signal and, in global mode, the peak fit (FWHM, SNR, `+` = fitted centre, circle = photometry aperture) |
| `n` | rename the aperture under the mouse: a text box at the top, **Enter** applies, **Esc** cancels |
| `Y` `G` `W` `R` (shift) | **curve colour** of the aperture under the mouse in the result plot: yellow, green, grey; `R` back to automatic (red is the target's). The aperture label shows it, e.g. `ref2 [Y]`. With `mode = "pymovie"` these are PyMovie's colours (yellow = tracking, at most two; the first red/green is the target) |
| ← / → | previous / next frame |
| PgUp / PgDn | −/+ 25 frames |
| Home / End, buttons `\|<` `>\|` | first / last frame |
| buttons `-10 s` / `+10 s` | jump 10 s (frame count from the timestamps) |
| `a`, button **Run** | analyse from the current frame to the end |
| `A`, button **Auto ap** (next to **Set target**; the **Auto** below the image is the display stretch) | **automatic apertures**: the star typed in the star field is the target (Enter not needed; empty: the recording's target, see [Fully automatic](#fully-automatic---auto)), references picked over the field; replaces the apertures. Then `a` runs |
| button **phot: auto** | photometry of the next run: auto (the better of the two by the references), circle, optimal; see [Run](#3-run) |
| buttons **tgt phot: off / auto**, **1-event: off / on** | experimental, off by default: the target's own photometry (next run) and the single-event search (applies at once); see [Run](#3-run) |
| `e`, button **Send** | send the report (`<movie>.report.json`, light curve, log, plots; an older PySyzygos: `<movie>.event.json`) to PySyzygos' Observation Manager (see [Run](#3-run)) |
| `s` / `l` | save / load apertures (`<movie>.apertures.json`) |
| `p` | plate-solve again (offline with ASTAP or a local astrometry.net, else uploads to nova.astrometry.net) |
| `i` | identify the stars in the apertures (local catalogue, else SIMBAD); stars without a name are tried again automatically |
| `N`, button **Names** | star names on the image on / off (default `[display] star_names`) |
| field **star**, button **Set target** | type the target star (Gaia DR3 id, `UCAC4 634-113397` or `UCAC4-634-113397`, `TYC 3574-1718-1`, `HIP ...`, RA Dec, any SIMBAD name, or the **asteroid**: `(476) Hedwig`, `476 Hedwig`, `2003 SB60`) and Enter: found in the local catalogue around the plate solution (offline; also stars too faint to see) and marked with open ticks and its name, following the drift frame by frame. An asteroid's position during the recording comes from JPL Horizons (network; topocentric with the recording's site), and the target is the catalogue star within 15″ of its path (else the asteroid's own position). Lookups run in the background: the window keeps responding while SIMBAD or Horizons think. **Set target** puts the target aperture exactly there (`u` then centres it on the peak) and names it after that star. Kept in `<movie>.target.json`; an empty field removes the marker. **Filled by itself** when a movie opens with an empty field: the target the recording names (`TARGET-STAR`, the star of `OBJNAME` "(140521) 2001 TS170 occ. UCAC4 355-198133" as DVTI / OccuRec write it, else `TARGET-RA` / `-DEC`), marked once the plate solution is there |
| Esc | stop plate solving / star identification |
| ctrl+o, button **Open** | open another recording (file dialog) |
| `f` | full screen (matplotlib) |
| `o` | zoom rectangle (matplotlib toolbar); click the house icon to reset |
| sliders **levels** / **gamma**, **Auto**, **per frame** | display only: drag the levels for manual black/white points (kept across frames); **Auto** returns to the automatic (zscale) stretch; **per frame** re-stretches every frame; gamma < 1 brightens faint stars. Defaults in `[display]` of the config |

### Fully automatic (`--auto`)

```bash
uv run pystarlight analyze --auto RUN.ravf                       # target from the recording
uv run pystarlight analyze --auto --target "TYC 3574-1718-1" RUN.ravf
uv run pystarlight analyze --batch --auto RUN.ravf               # no window: results, then exit
```

`--auto` plate-solves (offline, or with an upload to nova.astrometry.net when there is no local
solver: `--auto` is the request), places the apertures and runs. Key `A` in the viewer places them
only (solving first only offline): type the target in the star field at the top, click
**Auto ap** next to **Set target**, check the boxes, press `a`.

- **Target:** `--target` (any name the star field takes, or RA Dec), else the star field's entry
  (`<movie>.target.json`), else the recording's `TARGET-STAR` / `TARGET-RA` / `TARGET-DEC` (the
  camera writes them, see [CAPTURE.md](CAPTURE.md)), else OBJNAME: its star in
  `(476) Hedwig occ. UCAC4 442-124351` (OccuRec), or the asteroid alone, else a target aperture
  already placed. The
  aperture goes where the plate solution puts the star, faint or not.
- **References:** stars of the frame shown, of which [`[auto]`](src/pystarlight/config_template.toml)
  `references` (5) are taken: the brightest first, then always the one farthest from those
  chosen, among the brighter good ones. Left out (and counted in the status line): saturated
  (brightest pixel ≥ `max_peak`, 0.8, of full scale), faint (fitted peak < `min_snr`, 20, × sky
  noise), not star-shaped (FWHM outside 0.6–1.6 × the field's median: doubles, galaxies, hot
  pixels), at the edge (the box leaves the frame or touches a timestamp now or by the end of the
  drift), a neighbour in its box (spoils the local background), next to the target.
- `--batch` writes what **Run** writes (CSVs, figures, `event.json`, the field stack, the Tangra
  `.lc` and the movie copy when configured) and exits
  with 1 when no target or references were found.

On the test recording near Deneb the five automatic references gave the target a normalised
scatter of 8.9 % against 9.1 % with three chosen by hand (same photometry).

### 3. Run

Press `a` (or **Run**) on the frame to start from. All star apertures (target, references,
checks) track together:

- each star is located by a 2-D Gaussian **peak fit**;
- one **global shift + rotation** is fitted to all of them, weighted by how well each is measured,
  with outliers rejected, so wind-shake, drift and field rotation are followed by every aperture;
- when the **target fades** during the occultation (its fit fails, or it dims relative to the
  other stars; clouds dim all stars and do not count), it is left out of the tracking. Its
  aperture keeps following the field, plus the target's own slow offset, **interpolated between
  the start and end of the event**. A known event can also be given: `event=(first, last)`;
- photometry: by default **auto** (button **phot: auto**, `[analysis] photometry = "auto"`):
  every star is measured both ways in the same pass, and the run keeps the one whose
  **reference stars scatter less against each other** (each reference divided by the sum of the
  others; the target is never looked at, so an event cannot sway the choice). The status line
  and `event.json` (`photometry.choice`) say which and both scatters. The two methods:
  - Naylor's **optimal extraction** ([Naylor 1998](#references)): each pixel weighted by a
    circular Gaussian of the frame's seeing (the reference stars' FWHM, median weighted by
    SNR²) at the tracked position, the same profile for every star so that profile errors
    cancel in the ratio. Linear in the data, so event depths stay unbiased. It lowers the noise
    of faint stars whose noise is mostly sky noise; it does nothing against scintillation;
  - a **circular aperture** with exact sub-pixel weights (radius 1.5 × FWHM unless set): better
    for bright stars and short exposures, where scintillation and a non-Gaussian PSF dominate.
  
  On the (476) Hedwig DVTI recording (1 s, star G 14.6 blended with the asteroid) auto kept the
  circle (references 3.9 % vs 4.9 %), with D and R within 1σ of PyOTE on PyMovie's apertures;
  with optimal the event's recovery depended on which faint references were added. On faint
  synthetic stars it keeps the optimal extraction. The button cycles auto → circle → optimal.
- **experimental: the target's own photometry** (`[analysis] target_photometry = "auto"`, default
  `"off"` until tested on more recordings). The choice above is made on the bright references, so
  a faint, sky-limited target gets their 1.5 FWHM circle, which takes in up to three times the sky
  of PyMovie's mask (CZ-Data: 5-20 % less SNR on faint targets at short exposures). With `auto` the
  target is also measured with circles of 0.6-1.5 × the frame's seeing (`target_radii_fwhm`) and
  with the optimal extraction, and keeps the one with the **lowest frame-to-frame noise** (robust:
  an occultation adds only its two edges) when it beats the run's photometry; its flux is divided
  by the aperture correction measured on the references (the same measurement over the run's), so
  magnitudes and depths stay on the stars' scale. Status line, `event.json`
  (`photometry.choice.target`: every candidate's noise) and the analysis log say what was taken.
  Viewer button **tgt phot: off / auto** (next run).
- **experimental: single-event search** (button **1-event: off / on**, `[analysis]
  step_single_event`, default off). The step fit's threshold grows with the number of rows, so a
  short event in a long recording can stay below it (2001 TS170: 3 frames of 40 ms at 20 % noise in
  2174 frames). With it on, when the step fit finds no event, the strongest dip of any width is
  compared with simulated noise of the same scatter, frame-to-frame correlation, length and search;
  kept as one D/R event (fitted on a window around it) when noise reaches it less often than
  `step_single_fap` (0.01). Status line, `event.json` (`step_fit.single_event`) and the log say so.
- **steps that look like clouds** (`[analysis] step_cloud_check`: `auto`, the default, tests them only when the references show
  clouds; `on` always; `off` never). Thin clouds drifting over
  the field dim each star at its own time, which the references' ensemble cannot remove: the
  target's curve shows waves, and the step fit may take their edges for D and R (Menoetius
  2026-01-04: three false steps of 24-34 % in the first minute). Each step is tested: **sharp?** (a
  ramp longer than `step_max_ramp_s`, 1 s, that fits clearly better is a cloud's edge; raise it
  for slow, gradual events), **larger than the clouds' steps in the references?** (each reference
  over the others through the same fit, within `step_cloud_window_s`, 60 s), and **under clouds**
  (the references below `step_cloudy_below`, 0.8, of their clear level) at least
  `step_cloudy_min_drop` (50 %) or a DNR of `step_cloudy_min_dnr` (2.5). A step failing a test is
  left out and the fit redone; it is drawn as a grey dashed line, listed under the figure with the
  reason, and kept in `event.json` (`step_fit.rejected_steps`) and the log, never in the reports.
- **cloud correction from sky apertures** (`[analysis] cloud_correction = "auto"`): with an
  aperture of role **sky** (key `k`, star-free, best close to the target) the sky background traces
  the cloud where it is. How each reference's flux follows the background beside it is fitted on
  the references (against each other) and every star corrected with its own background, the target
  with the nearest sky aperture's. Used only when that sky aperture fluctuates clearly over its
  noise, the references correlate (`cloud_min_r`, 0.5) and their scatter against each other drops
  by `cloud_min_gain` (10 %, each corrected with a fit of the others); status line, `event.json`
  (`photometry.cloud_correction`) and the log say whether and why. The CSVs keep the raw signals.

Written next to the movie:

| file | contents |
|---|---|
| `<movie>.csv` | light curves in **PyMovie's CSV layout: open it directly in PyOTE** |
| `<movie>.pystarlight.csv` | every column (fit positions, FWHM, peak SNR, tracking shift/rotation, ...) |
| `<movie>-summary.pdf/.png` | field with apertures, raw signals (target red and on top), normalised light curve vs UTC, drift |
| `<movie>-summary-mag.pdf/.png` | the same layout in **magnitudes** (fainter down): on the catalogue G scale of the identified references (their summed light, smoothed like the normalisation, gives each frame's zero point, so clouds drop out; V if they have no G), else Δmag to the references. On the target's curve: a multi-step fit (`steps.fit_steps`, in flux) with each level's 1 sigma band and every transition (D/R) with its UTC time and 1 sigma error bar, plus a close-up row of the transitions; the times are also in the viewer's status line (how it is fitted: [Event timing](#event-timing-the-automatic-step-fit)) |
| `<movie>-mag-hist.pdf/.png` | magnitude histograms: the target in each level of the step fit (e.g. before D, between D and R, after R), and below for comparison all check stars (role `c`; without any, the two references closest to the target's magnitude), each with a fitted Gaussian envelope (mean and sigma in the legend) |
| `<movie>.event.json` | the event: object (OBJNAME/OBJECT, else the ASTRID file-name prefix), target star (name, ids, G/V, RA/Dec, astrometric check), references and check stars, every fitted level (UTC span, flux and magnitude with error of the mean and per-frame scatter, or a 3 sigma 'fainter than' limit), every D/R (UTC, 1 sigma, chi^2 + 1 interval, Monte Carlo sigma, change, significance), D/R pairs nested from the inside with durations and the time base (accuracy, camera / trigger delay applied or not), the searched interval (no event: `events` is empty), the light-curve file names, the recording's metadata as read, and `recording.station`: site (with its source: GPS, config, recorder, none), observers, equipment and timing in one layout for RAVF, ADV and SER (`station.station_of`), and `integrity` (`ok` / `changed` / `none`: the recording's `STATION-DIGEST` checked). Key `e` / **Send** posts it to PySyzygos (below) |
| `<movie>.report.txt` | **IOTA-ES report form** (2.04, the DVTI+CAM template's layout), drafted with every `event.json` (`[output] iotaes_report`): D / R and duration of the step fit's first event (mid-exposure, not corrected for a camera delay), Acc_D / Acc_R its 1 sigma scaled to `iotaes_acc_ci` (default 0.95 = 1.96 sigma, as PyOTE's time error bar), recording and station data, the PySyzygos prediction and the diffraction fit (in ExtraComments) when there are. The config's `[observer]` e-mail, observatory, telescope type, aperture, focal length and method go in only when the recording names this observer or nobody. Address, weather, transparency and the like stay empty for the observer to complete |
| `<movie>.report.json` | **Tangra's JSON report** (format version 1, [H. Pavlov's spec](http://www.hristopavlov.net/json-report-format.html); the file Tangra 4 writes and IOTA Hub takes), rewritten with every `event.json` (`[output] json_report`). Filled: `result`, `event.date`, every event of the step fit (D / R final: mid-exposure, a known camera delay subtracted unless the time stamps contain it; `errorSeconds` 1 sigma, at least 0.001; `snr` = DNR), `timing` (VideoFrameAnalysis, source / device from the recording's time source; a recording naming none: `[output] time_source_default`, GPS, marked as assumed) and, only from the recording's metadata, asteroid, star, observers, site, aperture. `optionalData`: generator, equipment, timing (delays, exposure, video system and file format, embedded time stamps, the time stamps' check, shutter of known Sony sensors), recording, light curve. Observers, site name, telescope type, conditions, comments, submission and the prediction stay `null`: PySyzygos' Observation Manager completes and checks them |
| `<movie>.analysis-log.txt` | PyStarLight's own log of the analysis, sent with the report: recording and time base, the time stamps' check, stars, photometry choice, every step-fit level and transition, the reported times and how they were made, diffraction fit, prediction, and the messages of the session since Run |
| `<movie>.astrometry.json` | Gaia reduction (with the local catalogue): model, each star's O-C and magnitude, the apertures' RA/Dec and magnitudes |
| `<movie>.apertures.json` | the apertures, reloaded next time |
| `<movie>.wcs.fit` | the plate solution |
| `<movie>-stack.fits/.svg/.png/.pdf` | **stacked field**: all analysed frames registered with the tracked shift + rotation and averaged (`[output] stack_image`); FITS with the plate solution, figure with apertures, names, catalogue IDs, compass and 1′ scale bar. In the SVG the image and the annotation layers (`apertures`, `aperture-labels`, `stars`, `compass`) are separate groups |

**Sending the analysis to PySyzygos.** `e` (or **Send**) hands the report to PySyzygos'
observation GUI (`pysyzygos gui-observation`, port 8088): `<movie>.report.json` with the light
curve (`<movie>.csv`), the analysis log and the plots (`POST /api/obs/v1/report`, multipart). A
PySyzygos without that route yet gets `<movie>.event.json` as before. It opens the report of the
matching favorite with every field marked by its origin. Usually the
videos are analysed on the computer that runs PySyzygos, and then nothing needs setting: at
every start the observation GUI writes a connection file (`~/.config/pysyzygos/observation_api.json`
on Linux, `~/Library/Application Support/PySyzygos/` on macOS, `%APPDATA%\PySyzygos\` on
Windows) with its address, key and inbox folder. When the GUI is not running, the file is copied
into its inbox (listed at its next start). Without a connection file the job line says so. For a
PySyzygos on another computer, `[pysyzygos_observations] url` / `token` override the file (not
reached: queued in `~/.cache/pystarlight/outbox`, sent with the next one); `auto_send = true`
hands over after every Run. The server's answer appears in the job line.

**Saturated stars are left out.** A star whose brightest pixel reaches the camera's full scale
is clipped: its flux comes out too low, by an amount that follows the seeing, and optimal
extraction loses even more than the circle (a star peaking at twice full scale: about -23 %
with the circle, -33 % optimal). Such a star cannot normalise the target nor give a magnitude
zero point, and it is not repaired. Instead:

- on the frame, an aperture over a saturated star (brightest pixel >= 90 % of full scale) is
  labelled **SAT**, and placing one or giving it a role says so in the status line;
- after Run, a reference or check star saturated in more than 1 % of the frames is left out
  of the normalisation, the magnitude zero point and the check-star histograms, with a
  WARNING; a saturated target is flagged (its depth and magnitudes are not reliable, its
  D/R times are); if every reference is saturated they are kept, with a warning to pick
  fainter ones. Tracking still uses all stars (a clipped star is still symmetric);
- both CSV files carry a `# saturation:` header line, and `event.json` a
  `photometry.saturation` block (level and where it came from, the fraction of frames each
  aperture is saturated in, the ones left out, the warnings).

The full scale comes from the recording: `IMAGE-BIT-DEPTH` (RAVF), `PixelDepthPerPlane` (SER),
the ADV reader's `MaxPixelValue`; else a ceiling the data keep hitting exactly; else the data
type's (65535 for 16-bit data such as ASTRID's left-aligned 10 bit).

**Trying other choices:** after a run the result plot stays linked to the viewer. Changing a
role (`t` `r` `c` `k`) or a curve colour (`Y` `G` `W` `R`) over an aperture redraws it at once,
from the data already measured: e.g. make another star the target, drop a doubtful reference
(give it `c`), or colour the references apart. The summary files are saved again each time; the
CSV files keep what Run wrote (press Run again for those).

### Event timing: the automatic step fit

Every Run (and every redraw after a role change) also times the event, with no event window to
mark. `steps.fit_steps` fits a **piecewise-constant model** (a "multi-step function") to the
target's light curve. It finds how many levels there are, where they change, each
disappearance (D) and reappearance (R) time to a fraction of a frame with a 1 sigma error, and
each level's magnitude. The results go to the `-summary-mag` figure, the status line,
`-mag-hist` and `<movie>.event.json`.

**What is fitted.** The target's flux relative to the reference ensemble: the target signal
divided by the summed, smoothed signal of the references (the same ensemble that gives the
magnitude zero point, so clouds and transparency drop out). The fit is done in **flux**, not
magnitudes: the curve is linear, and an occulted star at zero or negative flux is no problem.
Magnitudes come afterwards, m = m0 - 2.5 log10(flux). m0 is on the catalogue G scale of the
identified references (V if none has G), else the result is Δmag to the references. Rows
without a value (NaN) are left out.

**How the steps are found.**

1. **Noise.** sigma is the point-to-point noise: the robust (MAD) rms of the frame-to-frame
   differences divided by sqrt 2. Steps barely change it.
2. **Change points.** These are found by circular binary segmentation ([Olshen et al. 2004](#references)). For each segment
   the fit tries the best single split, and also the best "box" (a short dip inside the
   segment, which no single split finds, e.g. a 0.4 s event in a long recording). A split
   is kept while it lowers the sum of squares by more than `penalty` · ln(n) in units of
   sigma² per change point (a box adds two). This is a BIC-like criterion: penalty 6 instead of
   the BIC's 2, because real curves have red noise (scintillation, slow drifts), and 6 is about
   6.4 sigma for 600 rows. At most 10 steps; a level has at least `min_len` = 2 frames.
3. **Backward elimination.** With all splits in place, the weakest change point is dropped
   while it no longer passes the threshold. The remaining points are then moved to their best
   place between their neighbours (three passes).
4. **Levels.** The mean flux of each level; the scatter is the robust rms of its frames, but at
   least sigma; the error of the mean is scatter / sqrt n.
5. **Clean-up.** A short level (≤ 2 · `min_len` frames) whose value lies between its neighbours
   is not an event: it is the frame or two that were only partly exposed during the step. It
   is joined to the nearer neighbour (step 6 models those frames). Then a step whose level
   change is less than `min_significance` = 5 times its error (both levels' errors combined)
   is removed, and the levels are recomputed until all steps pass.

**Where in the exposure the time stamps sit.** A recording says which instant of each exposure
its time stamps mark (`TIMESTAMP-REFERENCE`: `start`, `middle`, `end` or `unknown`; PyStarLight's
camera writes it). Without it the format decides: RAVF (ASTRID) stamps the exposure **start**;
ADV / AAV (DVTI, OccuRec) store the middle, but the time read (Adv2's `StartOfExposureTimestamp`,
as in PyMovie, so the CSV files for PyOTE are the same) is the **start**, the exposure is taken
from the frame; FITS `DATE-OBS` the start and `MIDTIME` the middle; SER and AVI are `unknown`. Before the fit, and in all figures, the times are moved to **mid-exposure**:
+½ exposure for start stamps (−½ for end), the exposure from the recording (else the frame
interval). On a 0.5 s ASTRID recording that is +0.25 s. The shift, its reason and the reference
are in `event.json` (`step_fit.time_base`); the CSV files keep the time stamps as recorded, so
in PyOTE give the time stamp position as usual.

**Transition times, below one frame.** Each frame is taken as an exposure of one frame interval
(the median spacing of the time stamps), centred on its mid-exposure time. A frame that the step falls
into therefore sees a mix of both levels, in proportion to the part of its exposure before the
step. The step time tau is scanned on a grid of 1/20 frame across the frames around the step
(up to 30 either side, at most half of each level). The chi² uses each level's own variance,
with the levels held fixed. The best tau is the D or R time. Its 1 sigma is the larger of:

- half the width of the chi² + 1 interval;
- the scatter of tau fitted to 300 simulated curves (the fitted step plus noise like the
  levels' scatter). This also counts the chance that the step lands a frame off, which the local
  chi² profile misses.

Both numbers are in `event.json` (`chi2_plus_1_interval_s`, `sigma_mc_s`) next to `sigma_s`.

**Magnitudes.** Each level's magnitude error is 1.0857 · error / flux, plus its per-frame
scatter. A level within 3 sigma of zero flux (the star is gone) has no magnitude, only a
"fainter than" limit at 3 sigma.

**Events.** D and R are paired from the inside out, like brackets: for D1 D2 R1 R2, D2 R1 is
the inner event and D1 R2 the outer, e.g. a double star or a satellite. Each pair's duration
error is the two sigmas added in quadrature.

**How well it works.** Events were injected into a real recording (single, short 0.4 s,
shallow, nested double). They were recovered within their sigma, with the normalised errors
(fit - true) / sigma having an rms of 0.85 - 1.25. In 200 noise-only curves the fit found no
step at all.

**Limits.** The model is a sharp step. Fresnel diffraction, the star's diameter and gradual
events (grazes, an extended or double star that is not resolved) are not modelled. For a
report, fit the CSV in PyOTE as well and compare; these times are a quick, independent
check. The partial-exposure model assumes the exposure fills the frame interval. With much
shorter exposures than the interval the sub-frame part is only approximate, but the sigma
(from the Monte Carlo) stays honest. When the recording does not say where its time stamps
sit (`unknown`: SER from other programs, AVI), they are taken as mid-exposure, which can be
off by half an exposure; the job line and `event.json` say so. Very strong red noise can still give a spurious slow step. The significance in the
status line and in `event.json` shows how strong each step is.

From Python:

```python
from pystarlight import steps
fit = steps.fit_steps(t, flux)          # t in s (e.g. seconds of the day), flux normalised
print(fit.describe())                   # D at ... ± ... s (change 98 %, 40 sigma); R at ...
report = steps.event_report(fit, date='2026-11-02', m0=11.2, band='G')   # as in event.json
```

### 4. Open in PyOTE

Load `<movie>.csv` in PyOTE like any PyMovie file. The target is the first light curve (PyOTE's
default); references and checks follow. The header carries the source path, the recording date
and, for RAVF/ADV, the camera metadata that PyOTE uses to fill its report form. In PyMovie mode
the file matches what PyMovie itself writes (checked line by line on a real recording); in
global mode `nmaskpx` is the effective, fractional pixel count of the aperture. Notes such as
the saturation check go into `#` header lines above the column header.

### Same thing from Python

```python
from pystarlight import Aperture, open_movie
from pystarlight.globaltrack import analyze_global

aps = [Aperture.centered_at('target', 946, 701, role='target'),
       Aperture.centered_at('ref1', 145, 907, role='reference'),
       Aperture.centered_at('ref2', 749, 598, role='reference'),
       Aperture.centered_at('sky', 600, 850, role='sky')]
with open_movie('recording.ravf') as mv:
    lc = analyze_global(mv, aps, photometry='optimal')   # default: 'aperture'
flux = lc.normalized()                   # target / smoothed sum of references, median 1
lc.to_pymovie_csv('recording.csv')       # for PyOTE
lc.to_csv('recording.pystarlight.csv')   # all columns
```

`analyze()` (no roles, PyMovie colours) reproduces PyMovie 4.2.8 exactly; use it to compare.
The step fit and the saturation check work on the result as in the viewer: `steps.fit_steps`
(above) and `saturation.level_of` / `saturation.report`.

## Example

PyMovie mode, the way PyMovie itself works (a yellow tracking star, the others follow it):

```python
from pystarlight import open_movie, analyze, Aperture
from pystarlight import normalize as nz
from pystarlight.timestamps import check_timing

aps = [
    Aperture.centered_at('target', 160, 120),                 # red: measured, follows yellow
    Aperture.centered_at('ref1',    80,  60, color='yellow'), # tracking star
    Aperture.centered_at('ref2',   250, 180),
]
with open_movie('Pelican_Nebula.ravf') as mv:   # .avi .mov .ser .adv .aav .ravf or a FITS folder
    lc = analyze(mv, aps)

print(check_timing(lc.time).summary())
flux = nz.normalize(lc['target']['signal'], lc['ref1']['signal'] + lc['ref2']['signal'], window=101)
lc.to_csv('out.csv')
```

### Analog video with a VTI

```python
from pystarlight.timestamps import VtiReader

vti = VtiReader('iota3-full', width=720)        # profiles: pystarlight.timestamps.PROFILES
with open_movie('occ.avi') as mv:
    img = mv.read(1).image                      # frame 0 is often damaged
    for box, digit in [(0, 0), (1, 5)]:         # ... until vti.missing_digits() == []
        vti.train(img, 'upper', box, digit)
    lc = analyze(mv, aps, vti=vti, fields=True) # one row per field, each with its own time
vti.save('occ-vti')                             # PyMovie-compatible profile files
```

`VtiReader.from_pymovie_folder(folder)` loads a profile already trained in PyMovie.

### Dark / flat calibration

```python
from pystarlight import Calibration

cal = Calibration.from_videos(dark='dark.ravf', flat='flat.ravf')   # either may be omitted
cal.save('cal.npz')                                     # pystarlight analyze --calibration cal.npz
lc = analyze(mv, aps, calibration=cal)                  # applied to the aperture boxes only
```

### Figures

```python
from pystarlight import plot
with plot.style():                                      # journal-style rcParams, 300 dpi
    fig = plot.summary(lc, image, aps, target='target', references=['ref1', 'ref2'])
    plot.save(fig, 'event')                             # event.pdf, event.png
```
`plot.frame`, `plot.lightcurve`, `plot.tracking`, `plot.timing` draw single panels on your own axes.

### Locate the target

```python
from pystarlight import wcs

# from two reference stars with known positions
sol = wcs.solve_two_stars(('18h12m10s +22d10m03s', 120, 80),
                          ('18h11m52s +22d02m41s', 600, 400),
                          '18h12m01s +22d07m00s', mirrored=False)

# or plate-solve with nova.astrometry.net (needs an API key)
img = wcs.prepare_for_astrometry(frame.image, redact_bottom=20)
fits_path = wcs.solve_astrometry_net(img, api_key, workdir='wcs')
x, y = wcs.target_pixel(wcs.load_wcs(fits_path), '18h12m01s +22d07m00s')
```

## Package layout

| module | contents |
|---|---|
| `movie` | `open_movie()`: AVI/MOV, SER, ADV/AAV, RAVF, FITS folder → `Frame(index, image, date, time, status)` |
| `preprocess` | gamma, CMOS defect pixels, hot pixels, line-noise filter, dark/flat |
| `photometry` | robust background, star mask, brightest-pixel centroid, default mask, TME, `measure_aperture()` |
| `tracking` | `Aperture`, `Tracker` (0/1/2 yellow apertures, field rotation), `TrackPath` |
| `pipeline` | `analyze()` (PyMovie-exact) → `LightCurves`, with progress/cancel hooks for a worker thread |
| `globaltrack` | `analyze_global()`: roles, peak fits, global shift + rotation, occultation-aware target tracking, optimal extraction or sub-pixel apertures |
| `steps` | event timing: multi-step fit of the target's flux, D/R times with 1 sigma, `event_report` |
| `saturation` | full scale of a recording, saturated frames per aperture, which stars to leave out |
| `stacking` | registered field stack (FITS with the plate solution, annotated SVG/PNG/PDF) |
| `export` | PyMovie-layout CSV for PyOTE |
| `station` | station data (site, observers, equipment, timing) of RAVF / ADV / SER recordings for `event.json` |
| `iotaes` | IOTA-ES report form text from `event.json` + `[observer]` (`<movie>.report.txt`) |
| `json_report` | Tangra's JSON report (`<movie>.report.json`) and the analysis log from `event.json` |
| `report_push` | hands `event.json` to PySyzygos' observation report (server, inbox or queue) |
| `config` | private config from the template, first-time defaults from PySyzygos' `sites.py` (`pystarlight config`) |
| `timestamps` | `VtiReader` (IOTA 2/3, BoxSprite, Kiwi NTSC/PAL, GHS), `check_timing()`, midnight rollover |
| `wcs` | astrometry.net client (online and local), two-star solution, WCS → pixel, star names and target look-up (local Gaia DR3, SIMBAD, VO), Gaia DR3 reduction (`wcs.reduce`) |
| `calibrate` | master dark/flat, gain and defect maps, per-aperture correction |
| `normalize` | reference-star normalisation, relative flux, Δmag, SNR |
| `plot` | publication figures (matplotlib) |
| `autopick` | automatic reference stars: candidates with fit, SNR and peak, `pick_references` (left out with a reason, spread over the field) |
| `viewer` | `pystarlight analyze`: step frames, timestamps, place apertures (by hand or `--auto`), run, `--batch` |
| `cli` | the `pystarlight` command: analyze, player, camera, config |
| `capture` | the camera program and the player (Qt), see [CAPTURE.md](CAPTURE.md) |

## Things to know

- **Same numbers as PyMovie.** `tests/test_parity.py` and the parity test in
  `tests/test_timestamps.py` run the original PyMovie code on the same data and compare.
  They run when `pymovie` can be imported (PyMovie's own environment) and are skipped otherwise.
- **PyMovie quirks are kept** so results match; each is marked `PyMovie quirk` in the code.
  The largest: `bkstd` comes out too high when a star is inside the aperture.
- **Mirrored images.** PyMovie's two-star solution assumes a non-mirrored image. For an image
  seen through an odd number of mirrors (e.g. a star diagonal) pass `mirrored=True`, or the
  target lands at its mirror position, typically tens of pixels away. Check with a third star.
- **New code** (not in PyMovie): global mode (`globaltrack`, with its own optimal extraction
  after Naylor 1998), `steps` (event timing), `saturation`, `stacking`, `normalize`,
  `timestamps.timing`, `plot`, `viewer`, plate solving offline and the Gaia reduction
  (`wcs.reduce`), local catalogue names, `station`, `report_push`, the `mirrored` option,
  per-aperture calibration, and the capture program and player.
- **Not taken from PyMovie:** its own NRE / Naylor extraction and GCE (global mode has its
  optimal extraction instead), the finder (the stacked field takes its place), `.pymovie`
  record files.
- `ocr.py`, `wcs/manual.py` and `wcs/astrometry_client.py` are kept as close to PyMovie's
  files as possible (and excluded from linting) so upstream fixes are easy to carry over.
- The RAVF reader is tested on real ASTRID recordings, the ADV reader on a real DVTI+CAM
  recording. ADV needs the `adv` extra; `Adv2` 1.2.0 is patched at run time for numpy 2.

## References

Methods and software this project builds on or follows. Please cite the original work when
you publish results obtained with PyStarLight.

**Occultation analysis**

- Anderson, B., *PyMovie* (light curves from occultation videos; most of PyStarLight's
  processing is derived from version 4.2.8) and *PyOTE* (occultation timing),
  https://github.com/bob-anderson-ok/pymovie, https://github.com/bob-anderson-ok/py-ote.
- IOTA-ES asteroidal occultation report form 2.03 (the layout PySyzygos fills from
  `event.json`) and 2.04 (the DVTI+CAM template, written as `<movie>.report.txt`),
  https://www.iota-es.de.

**Astrometry and plate solving**

- Lang, D., Hogg, D. W., Mierle, K., Blanton, M., Roweis, S. 2010, *Astrometry.net: Blind
  astrometric calibration of arbitrary astronomical images*, AJ 139, 1782,
  doi:10.1088/0004-6256/139/5/1782 (online at nova.astrometry.net, offline with `solve-field`).
- Kleijn, H., *ASTAP, Astrometric STAcking Program*, www.hnsky.org (offline plate solver with
  its own star databases; Windows, Linux, macOS).
- Skrutskie, M. F., et al. 2006, *The Two Micron All Sky Survey (2MASS)*, AJ 131, 1163
  (the 4200-series astrometry.net index files).
- Assafin, M., Vieira Martins, R., Camargo, J. I. B., Andrei, A. H., Da Silva Neto, D. N.,
  Braga-Ribas, F. 2011, *PRAIA - Platform for Reduction of Astronomical Images Automatically*,
  in Gaia follow-up network for the solar system objects, Gaia-FUN-SSO workshop proceedings,
  eds. P. Tanga & W. Thuillot, IMCCE, p. 85 (the Gaia reduction of `wcs.reduce`: polynomial
  plate model, one-by-one O-C rejection).

**Catalogues**

- Gaia Collaboration, Prusti, T., et al. 2016, *The Gaia mission*, A&A 595, A1,
  doi:10.1051/0004-6361/201629272.
- Gaia Collaboration, Vallenari, A., et al. 2023, *Gaia Data Release 3: Summary of the
  content and survey properties*, A&A 674, A1, doi:10.1051/0004-6361/202243940.
- Zacharias, N., et al. 2013, *The Fourth US Naval Observatory CCD Astrograph Catalog
  (UCAC4)*, AJ 145, 44, doi:10.1088/0004-6256/145/2/44.
- Høg, E., et al. 2000, *The Tycho-2 catalogue of the 2.5 million brightest stars*, A&A 355,
  L27.
- Wenger, M., et al. 2000, *The SIMBAD astronomical database*, A&AS 143, 9,
  doi:10.1051/aas:2000332.

**Photometry and timing**

- Naylor, T. 1998, *An optimal extraction algorithm for imaging photometry*, MNRAS 296, 339,
  doi:10.1046/j.1365-8711.1998.01314.x (the **Optimal** photometry option).
- Olshen, A. B., Venkatraman, E. S., Lucito, R., Wigler, M. 2004, *Circular binary
  segmentation for the analysis of array-based DNA copy number data*, Biostatistics 5, 557,
  doi:10.1093/biostatistics/kxh008 (the change-point search of the step fit, `steps`).

**Software**

- Astropy Collaboration, Price-Whelan, A. M., et al. 2022, *The Astropy Project*, ApJ 935,
  167, doi:10.3847/1538-4357/ac7c74 (WCS, coordinates, FITS).
- Ginsburg, A., Sipőcz, B. M., et al. 2019, *astroquery*, AJ 157, 98,
  doi:10.3847/1538-3881/aafc33 (SIMBAD and VO look-ups).
- PySyzygos (occultation predictions, favorites, the local Gaia DR3 extract, the observation
  report), https://github.com/pyzahl/PySyzygos.

## Licence

MIT (see `LICENSE`): free to use, modify and redistribute, also in commercial or closed
software, as long as the copyright notices are kept. Most of the processing is derived from
PyMovie by Bob Anderson, also MIT; its notice is in `LICENSES/MIT-PyMovie.txt` and must be kept
too. `wcs/astrometry_client.py` follows the client published by astrometry.net (BSD licence).
