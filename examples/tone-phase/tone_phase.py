#!/usr/bin/env python3
#
# tone_phase.py: a cable's movement, live, from the phase of the chip's tone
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
# The radio chip plays a tone of its own on TX1. A splitter divides it
# between the two receivers, through two cables:
#
#                       +-- a short cable, still ----------- RX1
#     TX1 --- splitter -+
#                       +-- a long cable, the one you move -- RX2
#
# TX2 stays silent. Moving the long cable changes its electrical length
# by micrometres, which turns the phase of the tone that comes out of it.
# This program measures both phases 1000 times a second, takes RX1's off
# RX2's, and shows the result live, until you close the window.
#
#     python3 examples/tone-phase/tone_phase.py --board zesdr-XXXX.local
#
# The radio's mechanics are in ../../common.

import argparse

import numpy as np

from common.chart import LiveChart, phase_chart
from common.levels import TX_GAIN_MIN, level_received
from common.radio import open_radio
from common.receive import Downmixed, Receiver
from common.run import run

FREQUENCY = 1.5e9                       # Hz: the carrier.
RATE = 3.84e6                           # Samples a second on each receiver.
MTU = 1500                              # Bytes in a network packet: no jumbo frames needed.

TONE = 1                                # The chip's tone at TONE / 32 of the rate: 120 kHz.
TONE_LEVEL = 6                          # dB below full scale.
DECIMATION = 32                         # The board's downmixers: 120 000 samples a second.
AVERAGE = 120                           # Of those, averaged into one measurement: 1000 a second.
SETTLE = 100                            # Measurements skipped while the downmixers' filters settle.
SHOWN = 3                               # Seconds the live window shows.


# The measurement. The board's downmixers move the tone to 0 Hz: what
# was A * exp(j * (2*pi * f * t + phi)) arrives as A * exp(j * phi), the
# tone's amplitude and phase, filtered and decimated by 32 on the board.
# Averaging AVERAGE of those samples decimates once more, to 1000
# measurements a second: enough for movements up to 500 Hz, and the
# average of 120 samples has sqrt(120) = 11 times less random noise than
# one of them.

def measure(pending, samples):
    """The averages of every AVERAGE samples that `pending` (what was left
    over) and `samples` make, and what is left over now."""
    pending = np.concatenate([pending, samples])
    whole = len(pending) // AVERAGE * AVERAGE
    return pending[:whole].reshape(-1, AVERAGE, 2).mean(axis=1), pending[whole:]


# The correction. Both receivers get the same tone from the same
# transmitter, and share the chip's oscillators: the oscillators' own
# noise turns both phases alike. Taking the short cable's phase off the
# long one's, angle(h2 * conj(h1)) = angle(h2) - angle(h1), leaves only
# the difference between the two cables, and the short one is still.
# Unwrapping removes the jumps of 2*pi that angle() makes at +-pi, on
# from where the last batch ended. What is shown is counted from the
# first value: only changes matter, not the constant angle between the
# two cables.

def phase(h, last):
    """The long cable's phase (RX2), the short one's (RX1) taken off,
    unwrapped on from `last` (None at the start)."""
    angle = np.angle(h[:, 1] * np.conj(h[:, 0]))
    if last is None:
        return np.unwrap(angle)
    return np.unwrap(np.concatenate([[last], angle]))[1:]


def main():
    parser = argparse.ArgumentParser(description="A cable's movement, live, as the phase of the chip's tone")
    parser.add_argument("--board", help="the board's address (default: the board this runs on)")
    parser.add_argument("--output", help="a chart of the whole run to write at the end, a new file")
    args = parser.parse_args()
    wavelength = 299_792_458.0 / FREQUENCY
    rate = RATE / DECIMATION / AVERAGE                  # Measurements a second.

    with open_radio(args.board, FREQUENCY, RATE, MTU, both=True) as radio:
        radio.tone(TONE, TONE_LEVEL, channels=1)        # The chip's tone, on TX1 alone.
        with Receiver(radio, checks=False) as rx:       # The levels, from a short look at the samples.
            found = level_received(radio, rx)
        radio.tx.set_gain(TX_GAIN_MIN, channel=2)       # TX2 as quiet as it goes: only TX1 is cabled.
        print(f"RX1 {found.rx_gains[0]} dB, RX2 {found.rx_gains[1]} dB: "
              f"peaks {100 * found.peaks[0]:.0f} % and {100 * found.peaks[1]:.0f} %")

        pending, skip, last, start = np.empty((0, 2), complex), SETTLE, None, None
        print("live: move the long cable; close the window or press Ctrl-C to stop")
        with Downmixed(radio, TONE * RATE / 32, DECIMATION) as dmx, \
                LiveChart(rate, wavelength, figures=dmx.figures, seconds=SHOWN) as live:
            for counter, samples in dmx.packets():
                h, pending = measure(pending, samples)
                h, skip = h[skip:], max(skip - len(h), 0)       # The first SETTLE left out.
                if len(h):
                    phi = phase(h, last)
                    last, start = phi[-1], phi[0] if start is None else start
                    live.add(phi - start)
                if not live.open:                       # Closed, or Ctrl-C.
                    break
        print(f"{len(live.phi)} measurements, {dmx.gaps} gaps in the stream")

    if args.output:
        phase_chart(args.output, live.phi, rate, wavelength)
        print(f"chart: {args.output}")


if __name__ == "__main__":
    run(main)
