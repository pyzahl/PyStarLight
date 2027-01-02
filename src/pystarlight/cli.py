"""`pystarlight`: one command for all of PyStarLight's programs (also `python -m pystarlight`).

    pystarlight analyze FILE    analyse a recording: photometry, event timing, report (also: analyse)
    pystarlight transit FILE    exoplanet transits (experimental): a movie, or a light-curve file
    pystarlight player FILE     play a recording with its GPS / time stamps, frame status, stack & solve
    pystarlight camera          record on the Raspberry Pi 5 (GPS-timed frames)
    pystarlight retime FILE     frame times from a GPS 1PPS LED flash: RAVF copy with UTC times
    pystarlight tesscut STAR    TESS pixels from MAST around a star (an asteroid's track too); --gui
    pystarlight tessocc FOLDER  fit a tesscut folder: star + moving asteroid (TESS PRF), centre time
    pystarlight movie FILE      compressed copy: H.264 MP4 (to look at) or --lossless FFV1 MKV
    pystarlight config ...      the private config: init, path, show, sites
    pystarlight settings        the private config in a form editor (Qt)
    pystarlight doctor          check the installation: what is missing and how to fix it
    pystarlight FILE            = pystarlight analyze FILE
    pystarlight                 = pystarlight analyze (a file dialog)

The older names stay as commands of their own: pystarlight-view (= analyze), pystarlight-player
(pystarlight-review before), pystarlight-camera, pystarlight-config.
"""

from __future__ import annotations

import os
import sys

TOOLS = {
    "analyze": ("analyse a recording: photometry, event timing (D/R), astrometry, event.json",
                "pystarlight.viewer"),
    "transit": ("exoplanet transits (experimental): fit a movie's or a TESS / CSV light curve",
                "pystarlight.transit_viewer"),
    "player": ("play a recording: GPS / time stamps, dropped frames, stack & plate solve",
               "pystarlight.capture.player"),
    "camera": ("record on the Raspberry Pi 5: live view, GPS-timed RAVF / SER", "pystarlight.capture.app"),
    "retime": ("frame times from a GPS 1PPS LED flash in the field: a RAVF copy with UTC times",
               "pystarlight.retime"),
    "tesscut": ("TESS pixel series from MAST (TESScut / target pixel files) as a FITS frame folder",
                "pystarlight.tesscut"),
    "tessocc": ("fit a TESS occultation by a moving asteroid on the pixels: centre time, depth",
                "pystarlight.tessocc"),
    "movie": ("compressed copy of a recording: H.264 MP4 to look at, or --lossless FFV1 MKV",
              "pystarlight.tangra"),
    "config": ("the private config: init, path, show, sites", "pystarlight.config"),
    "settings": ("the private config in a form editor: every key with its help", "pystarlight.settings"),
    "doctor": ("check the installation: what is missing and how to fix it", "pystarlight.doctor"),
    # TEMPORARY (VEYE IMX265 word slips; remove with slip_repair.py)
    "slip-repair": ("repair IMX265 recordings hit by the camera's word slip (temporary)",
                    "pystarlight.slip_repair"),
}
ALIASES = {"analyse": "analyze", "view": "analyze", "viewer": "analyze", "review": "player",
           "play": "player", "capture": "camera", "check": "doctor", "preferences": "settings"}


def usage() -> str:
    """The help text: version, commands with their one-line descriptions, aliases.

    Returns:
        str: the text.
    """
    from . import __version__
    lines = [f"PyStarLight {__version__}: occultation light curves, from the camera to the report.",
             "", "usage: pystarlight <command> [options]     (pystarlight <command> --help for more)", ""]
    lines += [f"  {name:9s} {text}" for name, (text, _) in TOOLS.items()]
    lines += ["", "  pystarlight FILE   = analyze FILE;  pystarlight   = analyze with a file dialog",
              "  analyse = analyze, review = player"]
    return "\n".join(lines)


def main(argv=None) -> int:
    """Entry point of `pystarlight`: dispatch to a subcommand's main().

    A file, an option of analyze or nothing goes to analyze.

    Args:
        argv (list[str] | None): arguments without the program name; None: sys.argv[1:].

    Returns:
        int: exit status (2: unknown command, 1: Qt missing for a Qt tool).
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    first = argv[0] if argv else ""
    if first in ("-h", "--help", "help"):
        print(usage())
        return 0
    if first in ("-V", "--version", "version"):
        from . import __version__
        print(f"PyStarLight {__version__}")
        return 0
    name = ALIASES.get(first, first)
    if name in TOOLS:
        argv = argv[1:]
    else:                               # a file, an option of analyze, or nothing: analyze
        if first and not first.startswith("-") and not os.path.exists(first) and first.isidentifier():
            print(f"pystarlight: unknown command '{first}'\n\n{usage()}", file=sys.stderr)
            return 2
        name = "analyze"
    import importlib
    try:
        module = importlib.import_module(TOOLS[name][1])
    except ImportError as e:            # no Qt for the player / camera: say what to install
        if "PySide6" not in str(e):
            raise
        print(f"pystarlight {name}: {e}", file=sys.stderr)
        return 1
    return module.main(argv) or 0


if __name__ == "__main__":
    sys.exit(main())
