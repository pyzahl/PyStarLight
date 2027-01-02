"""A small window for `pystarlight tesscut`: what TESS has at a star, fetch a pixel series, look at it.

    pystarlight tesscut --gui        (or pystarlight tesscut without a star)

Star and / or asteroid + event time (UTC) -> Look up: the target and the list of data sets (FFI
sectors, 2 min / 20 s target pixel files). Pick a row (or leave the sector at 0: the one with the
event), Fetch: download, write the FITS frame folder (tesscut.run). The preview shows the median
frame (sqrt stretch) with the target, the asteroid's track seen from TESS and its closest approach,
and a quick light curve: the sum of 3 x 3 TESS pixels around the target (click on the image to move
it), against a running median of 11 cadences below. Fit model runs tessocc (star + moving asteroid on
the pixels, centre time; the figure in its own window). Open in Analyze starts `pystarlight analyze`
on the folder. Network work runs in a thread; the window stays live.

Tk (stdlib) + matplotlib's TkAgg; nothing here is needed by the library.
"""

from __future__ import annotations

import queue
import subprocess
import sys
import threading
import traceback
from pathlib import Path

import numpy as np

from . import tesscut as tc


def main(argv=None, prefill: "tc.Request | None" = None, fetch_now: bool = False,
         quit_after_s: float = 0.0) -> int:
    """The window; prefill: the form's values (pystarlight tesscut ... --gui), fetch_now: Fetch at once,
    quit_after_s: close after that many seconds (tests, screenshots).

    Args:
        argv (list[str] | None): not used.
        prefill (tesscut.Request | None): the form's values (None: the defaults).
        fetch_now (bool): fetch at once.
        quit_after_s (float): close after this many seconds (0: stays open).

    Returns:
        int: exit code, 0.
    """
    import tkinter as tk
    from tkinter import filedialog, ttk

    import matplotlib
    matplotlib.use("TkAgg")
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
    from matplotlib.figure import Figure
    from matplotlib.patches import Rectangle

    root = tk.Tk()
    root.title("PyStarLight: TESS pixels from MAST")
    jobs: queue.Queue = queue.Queue()
    state = {"obs": [], "located": None, "result": None, "xy": None, "busy": False}

    form = ttk.Frame(root, padding=6)
    form.grid(row=0, column=0, sticky="ns")
    plotf = ttk.Frame(root)
    plotf.grid(row=0, column=1, sticky="nsew")
    root.columnconfigure(1, weight=1)
    root.rowconfigure(0, weight=1)

    v = {k: tk.StringVar(value=d) for k, d in (
        ("star", ""), ("asteroid", ""), ("event", ""), ("hours", "3"), ("source", "ffi"), ("sector", "0"),
        ("size", "25"), ("zoom", "3"), ("out", str(Path.cwd() / "mast_data")), ("diameter", ""))}
    keep = tk.BooleanVar(value=False)
    if prefill is not None:
        for key in ("star", "asteroid", "event", "hours", "source", "sector", "size", "zoom", "out"):
            v[key].set(str(getattr(prefill, key)))
        keep.set(prefill.keep_flagged)
    rows = [("Star", "star", "RA Dec, TIC n, Gaia DR3 n, UCAC4 / TYC, a name"),
            ("Asteroid", "asteroid", "e.g. (488) Kreusa: track seen from TESS"),
            ("Event (UTC)", "event", "YYYY-MM-DDTHH:MM[:SS]"),
            ("+- hours", "hours", "frames around the event (0: all)"),
            ("Sector", "sector", "0: the one with the event, else the last"),
            ("Size (TESS px)", "size", "FFI cut-out, 21\"/px"),
            ("Zoom", "zoom", "output px per TESS px"),
            ("Diameter (km)", "diameter", "asteroid, for Fit model (optional)")]
    r = 0
    for label, key, hint in rows:
        ttk.Label(form, text=label).grid(row=r, column=0, sticky="w")
        ttk.Entry(form, textvariable=v[key], width=30).grid(row=r, column=1, sticky="we")
        ttk.Label(form, text=hint, foreground="grey").grid(row=r + 1, column=1, sticky="w")
        r += 2
    ttk.Label(form, text="Source").grid(row=r, column=0, sticky="w")
    ttk.Combobox(form, textvariable=v["source"], values=tc.SOURCES, state="readonly", width=10).grid(
        row=r, column=1, sticky="w")
    r += 1
    ttk.Checkbutton(form, text="keep flagged cadences", variable=keep).grid(row=r, column=1, sticky="w")
    r += 1
    ttk.Label(form, text="Output").grid(row=r, column=0, sticky="w")
    outrow = ttk.Frame(form)
    outrow.grid(row=r, column=1, sticky="we")
    ttk.Entry(outrow, textvariable=v["out"], width=24).pack(side="left", fill="x", expand=True)
    ttk.Button(outrow, text="...", width=3, command=lambda: v["out"].set(
        filedialog.askdirectory(initialdir=v["out"].get()) or v["out"].get())).pack(side="left")
    r += 1
    buttons = ttk.Frame(form)
    buttons.grid(row=r, column=0, columnspan=2, pady=4, sticky="we")
    r += 1
    ttk.Label(form, text="TESS data at the target").grid(row=r, column=0, columnspan=2, sticky="w")
    r += 1
    lst = tk.Listbox(form, height=10, width=64, font="TkFixedFont", exportselection=False)
    lst.grid(row=r, column=0, columnspan=2, sticky="we")
    r += 1
    prog = ttk.Progressbar(form, mode="determinate", maximum=1.0)
    prog.grid(row=r, column=0, columnspan=2, sticky="we", pady=2)
    r += 1
    logw = tk.Text(form, height=14, width=64, wrap="word", font="TkFixedFont")
    logw.grid(row=r, column=0, columnspan=2, sticky="nsew")
    form.rowconfigure(r, weight=1)

    fig = Figure(figsize=(8, 7))
    ax_img = fig.add_subplot(2, 1, 1)
    ax_lc = fig.add_subplot(4, 1, 3)
    ax_rel = fig.add_subplot(4, 1, 4, sharex=ax_lc)
    canvas = FigureCanvasTkAgg(fig, master=plotf)
    NavigationToolbar2Tk(canvas, plotf).update()
    canvas.get_tk_widget().pack(fill="both", expand=True)

    def log(text: str) -> None:            # from any thread
        jobs.put(("log", text))

    def progress(got: int, total: int) -> None:
        jobs.put(("progress", (got, total)))

    def request() -> tc.Request:
        return tc.Request(v["star"].get().strip(), v["asteroid"].get().strip(), v["event"].get().strip(),
                          float(v["hours"].get() or 0), v["source"].get(), int(v["sector"].get() or 0),
                          int(v["size"].get() or 25), int(v["zoom"].get() or 3), v["out"].get(), keep.get())

    def background(name: str, work, done) -> None:
        if state["busy"]:
            log("busy: wait for the running job")
            return
        state["busy"] = True

        def go():
            try:
                jobs.put(("done", (done, work())))
            except Exception as e:                     # shown in the log, the window lives on
                jobs.put(("log", f"{name}: {e}"))
                if not isinstance(e, (LookupError, ValueError, RuntimeError, OSError)):
                    jobs.put(("log", traceback.format_exc(limit=4)))
                jobs.put(("done", (None, None)))
        threading.Thread(target=go, daemon=True).start()

    def look_up() -> None:
        try:
            req = request()
        except ValueError as e:
            log(f"form: {e}")
            return

        def work():
            located = tc.locate(req, log)
            return located, tc.observations(located[0][0], located[0][1], log=log)

        def done(got):
            state["located"], state["obs"] = got
            state["for"] = (req.star, req.asteroid, req.event, req.hours)
            lst.delete(0, "end")
            for o in state["obs"]:
                lst.insert("end", o.label())
            ev = tc.parse_utc(req.event) if req.event else None
            for k, o in enumerate(state["obs"]):
                if ev is not None and o.covers(ev):
                    lst.itemconfig(k, foreground="darkgreen")
            log(f"{len(state['obs'])} data sets" + (" (green: covers the event)" if ev else ""))
        background("look up", work, done)

    def on_pick(_event=None) -> None:
        sel = lst.curselection()
        if sel:
            o = state["obs"][sel[0]]
            v["sector"].set(str(o.sector))
            if o.source != "ffi" or v["source"].get() not in ("ffi", "tica"):
                v["source"].set(o.source)

    def fetch() -> None:
        try:
            req = request()
        except ValueError as e:
            log(f"form: {e}")
            return
        same = state["located"] is not None and state.get("for") == (req.star, req.asteroid, req.event,
                                                                    req.hours)
        located, obs = (state["located"], state["obs"] or None) if same else (None, None)
        prog["value"] = 0

        def work():
            return tc.run(req, progress, log, obs=obs, located=located)

        def done(res):
            state["result"], state["xy"] = res, None
            draw()
            log(f"done: {res.folder}")
        background("fetch", work, done)

    def open_analyze() -> None:
        res = state["result"]
        if res is None:
            log("fetch something first")
            return
        subprocess.Popen([sys.executable, "-m", "pystarlight", "analyze", str(res.folder)])
        log(f"pystarlight analyze {res.folder}")

    def fit_model() -> None:
        res = state["result"]
        if res is None or not res.track:
            log("Fit model needs a fetch with an asteroid")
            return
        try:
            dia = float(v["diameter"].get()) if v["diameter"].get().strip() else None
        except ValueError:
            log("diameter: a number (km)")
            return
        from . import tessocc

        def work():
            return tessocc.run(res.folder, diameter_km=dia, log=log)

        def done(got):
            _, _, png = got
            win = tk.Toplevel(root)
            win.title(png.name)
            img = tk.PhotoImage(file=str(png))
            lbl = ttk.Label(win, image=img)
            lbl.image = img
            lbl.pack()
        background("fit model", work, done)

    def draw() -> None:
        res = state["result"]
        if res is None:
            return
        cube, idx = res.cube, res.idx
        ra, dec, name = res.target
        tx, ty = cube.pixel(ra, dec)
        x, y = state["xy"] or (tx, ty)
        med = np.nanmedian(cube.flux[idx], axis=0)
        lo = np.nanpercentile(med, 1)
        ax_img.clear()
        ax_img.imshow(np.sqrt(np.clip(med - lo, 0, None)), origin="lower", cmap="gray")
        ax_img.plot(tx, ty, "+", color="red", ms=14, mew=1.5, label=name)
        ax_img.add_patch(Rectangle((round(x) - 1.5, round(y) - 1.5), 3, 3, fill=False,
                                                      color="yellow", lw=1))
        ev = tc.parse_utc(res.info["request"]["event"]) if res.info["request"]["event"] else None
        if res.track:
            a, d = tc.track_at(res.track, cube.mid_unix[idx])
            px = np.array([cube.pixel(ai, di) for ai, di in zip(a, d)])
            ax_img.plot(px[:, 0], px[:, 1], ".-", color="orange", ms=3, lw=0.8, label=res.asteroid)
            if res.closest:
                ca, cd = tc.track_at(res.track, np.array([res.closest[0]]))
                cx, cy = cube.pixel(float(ca[0]), float(cd[0]))
                ax_img.plot(cx, cy, "o", mfc="none", color="cyan", ms=10,
                            label=f"closest {tc.format_utc(res.closest[0])[11:21]} UTC")
        ax_img.legend(loc="upper right", fontsize=8)
        ax_img.set_title(f"S{res.info['sector']:03d} {res.info['source_text']}, {len(idx)} cadences of "
                         f"{cube.cadence_s:.0f} s (median); click: move the 3x3 box", fontsize=9)
        f = tc.aperture_curve(cube, idx, x, y, 1)
        t0 = ev if ev is not None else cube.mid_unix[idx[0]]
        tm = (cube.mid_unix[idx] - t0) / 60.0
        norm = f / np.nanmedian(f)
        ax_lc.clear()
        ax_lc.step(tm, norm, where="mid", lw=0.8)
        ax_lc.set_ylabel("3x3 sum / median")
        ax_rel.clear()
        from scipy.ndimage import median_filter
        rel = f / median_filter(f, 11, mode="nearest") - 1
        ax_rel.step(tm, 100 * rel, where="mid", lw=0.8, color="k")
        ax_rel.set_ylabel("% vs running median")
        ax_rel.set_xlabel("minutes from the event (UTC)" if ev is not None else "minutes")
        for axx in (ax_lc, ax_rel):
            if ev is not None:
                axx.axvline(0, color="grey", lw=0.6, ls=":")
            if res.closest:
                axx.axvline((res.closest[0] - t0) / 60.0, color="cyan", lw=0.8)
        k = int(np.nanargmin(rel))
        ax_rel.set_title(f"lowest: {100 * rel[k]:+.2f} % at {tc.format_utc(cube.mid_unix[idx[k]])[11:21]} "
                         "UTC (mid-cadence)", fontsize=9)
        fig.tight_layout()
        canvas.draw_idle()

    def on_click(event) -> None:
        if event.inaxes is ax_img and state["result"] is not None and event.xdata is not None:
            state["xy"] = (event.xdata, event.ydata)
            draw()

    canvas.mpl_connect("button_press_event", on_click)
    ttk.Button(buttons, text="Look up", command=look_up).pack(side="left")
    ttk.Button(buttons, text="Fetch", command=fetch).pack(side="left", padx=4)
    ttk.Button(buttons, text="Fit model", command=fit_model).pack(side="left", padx=4)
    ttk.Button(buttons, text="Open in Analyze", command=open_analyze).pack(side="left")
    lst.bind("<<ListboxSelect>>", on_pick)

    def poll() -> None:
        try:
            while True:
                kind, val = jobs.get_nowait()
                if kind == "log":
                    logw.insert("end", val + "\n")
                    logw.see("end")
                elif kind == "progress":
                    got, total = val
                    prog["value"] = got / total if total else 0.5
                elif kind == "done":
                    state["busy"] = False
                    prog["value"] = 0
                    cb, got = val
                    if cb is not None:
                        cb(got)
        except queue.Empty:
            pass
        root.after(100, poll)

    log("Star and / or asteroid + event (UTC), then Look up; pick a row, Fetch.")
    poll()
    if fetch_now:
        root.after(200, fetch)
    if quit_after_s:
        root.after(int(quit_after_s * 1000), root.destroy)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
