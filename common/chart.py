#
# chart.py: a phase drawn over time, into a file or live in a window
#
# Copyright (c) 2026 Milosch Meriac <meriac@bitqan.ae>
#    developed at Bitqan Systems Design (bitqan.ae)
#         From Idea to Manufacturable Product
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# SPDX-License-Identifier: Apache-2.0
#
#
# Two charts of one series, the phase against time, in mrad on the left
# axis and as the length of path it stands for on the right (2*pi of
# phase is one wavelength):
#
#     phase_chart("cable.png", phi, 24000, wavelength=0.2)   # into a file
#
#     live = LiveChart(24000, wavelength=0.2)                # in a window
#     while live.open:
#         live.add(phi)                                      # new values
#
# The file (matplotlib, light) shows every measurement as a thin light
# line and its 10 ms mean as a darker one. The window (pyqtgraph, dark)
# shows the last seconds asked for (LIVE_SECONDS unless told), redrawn up
# to LIVE_FPS times a second: the 10 ms means, with a translucent band
# from each 10 ms's lowest to its highest value. Both follow one
# validated palette, its light and its dark steps: the first series
# colour, recessive grid and axes.

import multiprocessing
import os
import queue as queues
import signal
import time

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

CHART_INK_2 = "#666666"                 # Text: the axes and the note.
CHART_GRID, CHART_AXIS = "#e7e7e7", "#c2c2c2"           # Gridlines, axes.
CHART_SERIES, CHART_SERIES_LIGHT = "#257de0", "#b6d5f8"  # The series, and its spread.
CHART_MEAN = 0.01                       # Seconds in the dark line's mean.
CHART_SIZE = (10, 4)                    # Inches.
CHART_DPI = 110
LIVE_SECONDS = 10                       # Seconds the live window shows, unless told.
LIVE_FPS = 60                           # The live window's redraws a second at most.
LIVE_CLOSE_TIMEOUT = 2.0                # Seconds the window's process is given to close.
# The live window's dark scheme, the palette's dark steps: the surface,
# the series and a translucent band of it, secondary ink, grid and axes.
LIVE_SURFACE, LIVE_INK_2, LIVE_AXIS = "#191919", "#9c9c9c", "#474747"
LIVE_SERIES, LIVE_BAND = "#338ced", (51, 140, 237, 70)
LIVE_GRID_ALPHA = 0.25                  # The grid's opacity, recessive.
LIVE_LINE = 2                           # Pixels: the mean's line.
LIVE_SIZE = (1100, 480)                 # Pixels: the window to start with.
LIVE_FIGURES_EVERY = 0.5                # Seconds between two updates of the figures' line.


def style(ax, wavelength, note):
    """The axes' labels, the path axis on the right, the note at the top,
    the palette's inks, grid and axes."""
    um_per_mrad = wavelength / (2 * np.pi) * 1e3
    ax.set_xlabel("time (s)", color=CHART_INK_2)
    ax.set_ylabel("phase (mrad)", color=CHART_INK_2)
    ax.text(0.01, 0.97, note, transform=ax.transAxes, va="top", color=CHART_INK_2, fontsize=9)
    right = ax.secondary_yaxis("right", functions=(lambda m: m * um_per_mrad, lambda u: u / um_per_mrad))
    right.set_ylabel(f"path at {299_792_458.0 / wavelength / 1e9:g} GHz (µm)", color=CHART_INK_2)
    for axis in (ax, right):
        axis.tick_params(colors=CHART_INK_2)
    ax.spines["top"].set_visible(False)
    for spine in list(ax.spines.values()) + [right.spines["right"]]:
        spine.set_color(CHART_AXIS)
    ax.grid(True, color=CHART_GRID, lw=0.6)


def headroom(ax):
    """Room above the data for the note at the top."""
    low, high = ax.get_ylim()
    ax.set_ylim(low, high + 0.12 * (high - low))


def phase_chart(path, phi, rate, wavelength):
    """`phi` (radians, `rate` values a second) drawn into a new PNG at
    `path` (FileExistsError when it exists, its directory made when
    missing): mrad on the left, the length of path for `wavelength`
    metres on the right, in micrometres."""
    t = np.arange(len(phi)) / rate
    mrad = 1e3 * np.asarray(phi)
    width = max(1, round(CHART_MEAN * rate))
    mean = np.convolve(mrad, np.ones(width) / width, "valid")

    fig = Figure(figsize=CHART_SIZE)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot()
    ax.plot(t, mrad, color=CHART_SERIES_LIGHT, lw=0.6)
    ax.plot(t[width // 2:width // 2 + len(mean)], mean, color=CHART_SERIES, lw=1.6)
    ax.set_xlim(0, t[-1] if len(t) else 1)
    style(ax, wavelength,
          f"light: each measurement ({1e6 / rate:.0f} µs)    dark: {1e3 * CHART_MEAN:.0f} ms mean")
    headroom(ax)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "xb") as f:
        fig.savefig(f, format="png", dpi=CHART_DPI, bbox_inches="tight", facecolor="white")


class LiveChart:
    """A window showing the last `seconds` of a phase (radians, `rate`
    values a second) as it arrives, drawn by pyqtgraph on Qt in the
    palette's dark scheme, as a context manager. `open` is False once the
    window is closed or Ctrl-C was pressed; `phi` holds everything added,
    for a file at the end.

    The window runs in a process of its own (window()): drawing a big
    window takes its time (about 24 ms a frame at 3840 x 2160), and in the
    program's own process it would hold up the measuring. add() only
    hands the new values over, a few kilobytes a second; the window
    redraws as often as its screen lets it, up to LIVE_FPS times a
    second. Ctrl-C is caught here and ends the run at the next check of
    `open`; the window's process ignores it and closes when told."""

    def __init__(self, rate, wavelength, figures=None, seconds=LIVE_SECONDS):
        """Takes the measurements' rate, the wavelength for the path's
        axis, `figures` (a function giving one line of text, shown at the
        window's top right and asked again every LIVE_FIGURES_EVERY
        seconds) and the seconds shown."""
        self.args = (rate, wavelength, figures is not None, seconds)
        self.figures, self.figured, self.chunks, self.stopped = figures, 0.0, [], False
        self.process = self.queue = self.closed = None

    def __enter__(self):
        """The window opened in its process; Ctrl-C caught from now on."""
        context = multiprocessing.get_context("spawn")  # A fresh process: no threads, no state copied.
        self.queue, self.closed = context.Queue(), context.Event()
        self.process = context.Process(target=window, args=(self.queue, self.closed, *self.args), daemon=True)
        self.process.start()
        self.sigint = signal.signal(signal.SIGINT, self.stop)
        return self

    def __exit__(self, *exc):
        """The window told to close and waited for; Ctrl-C as it was."""
        signal.signal(signal.SIGINT, self.sigint)
        self.queue.put(None)
        self.process.join(LIVE_CLOSE_TIMEOUT)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join()
        return False

    def stop(self, *_):
        """Ctrl-C: the run ends at the next check of `open`."""
        self.stopped = True

    @property
    def open(self):
        """Whether the window is still open and Ctrl-C was not pressed."""
        return not self.stopped and not self.closed.is_set() and self.process.is_alive()

    @property
    def phi(self):
        """Every value added so far."""
        return np.concatenate(self.chunks) if self.chunks else np.empty(0)

    def add(self, phi):
        """New values kept for the run and handed to the window, with the
        figures' line when its time has come."""
        phi = np.asarray(phi, dtype=float)
        self.chunks.append(phi)
        text, now = None, time.monotonic()
        if self.figures is not None and now - self.figured >= LIVE_FIGURES_EVERY:
            self.figured, text = now, self.figures()
        self.queue.put((phi, text))


def window(queue, closed, rate, wavelength, has_figures, seconds):
    """The live window's process: what arrives on `queue` (values and a
    figures' line, None to close) kept as a ring of 10 ms blocks (lowest,
    mean, highest) and drawn up to LIVE_FPS times a second; `closed` set
    when the window is closed."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)        # Ctrl-C is the program's to handle.
    import pyqtgraph as pg                              # Qt, loaded only in this process.
    from pyqtgraph.Qt import QtCore

    width = max(1, round(CHART_MEAN * rate))            # Values in a block.
    count = round(seconds * rate / width)               # Blocks in the window.
    state = {"ring": np.zeros((3, 0)), "pending": np.empty(0)}

    # The window, its axes and their labels, in the dark scheme.
    app = pg.mkQApp("ZeSDR")
    pg.setConfigOptions(antialias=False, background=LIVE_SURFACE, foreground=LIVE_INK_2)
    view = pg.GraphicsLayoutWidget(title="ZeSDR: the cable's phase, live")
    view.resize(*LIVE_SIZE)
    label = view.addLabel("", row=0, col=0, justify="right", color=LIVE_INK_2) if has_figures else None
    plot = view.addPlot(row=1, col=0)
    plot.showGrid(x=True, y=True, alpha=LIVE_GRID_ALPHA)
    plot.setLabel("bottom", "time before now (s)")
    plot.setLabel("left", "phase (mrad)")
    plot.showAxis("right")
    right = plot.getAxis("right")
    right.setScale(wavelength / (2 * np.pi) * 1e3)                      # mrad to um of path.
    right.setLabel(f"path at {299_792_458.0 / wavelength / 1e9:g} GHz (µm)")
    for side in ("left", "bottom", "right"):
        plot.getAxis(side).setPen(LIVE_AXIS)
        plot.getAxis(side).setTextPen(LIVE_INK_2)
    plot.setXRange(-seconds, 0, padding=0)
    plot.setMouseEnabled(x=False, y=True)
    plot.enableAutoRange(axis="y")

    # The band from each block's lowest to its highest value, and the mean.
    low, high = pg.PlotCurveItem(pen=None), pg.PlotCurveItem(pen=None)
    plot.addItem(pg.FillBetweenItem(low, high, brush=pg.mkBrush(LIVE_BAND)))
    mean = plot.plot(pen=pg.mkPen(LIVE_SERIES, width=LIVE_LINE))

    def update():
        """Everything that arrived taken into the ring, then drawn."""
        while True:
            try:
                item = queue.get_nowait()
            except queues.Empty:                        # Nothing more for now.
                break
            if item is None:
                app.quit()
                return
            phi, text = item
            if text is not None and label is not None:
                label.setText(text)
            values = np.concatenate([state["pending"], phi])
            whole = len(values) // width * width
            state["pending"] = values[whole:]
            if whole:
                blocks = 1e3 * values[:whole].reshape(-1, width)
                new = np.stack([blocks.min(axis=1), blocks.mean(axis=1), blocks.max(axis=1)])
                state["ring"] = np.concatenate([state["ring"], new], axis=1)[:, -count:]
        ring = state["ring"]
        if ring.shape[1]:
            t = (np.arange(ring.shape[1]) - ring.shape[1] + 1) * width / rate
            low.setData(t, ring[0])
            high.setData(t, ring[2])
            mean.setData(t, ring[1])

    timer = QtCore.QTimer()
    timer.timeout.connect(update)
    timer.start(round(1000 / LIVE_FPS))
    view.show()
    app.exec()
    closed.set()
