#
# levels.py: the gains set so that the receiver sees 80 % of full scale, safely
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
# A receiver digitises its input with an ADC of a fixed range, its full
# scale. Too little signal and the ADC's few bits and the receiver's noise
# swamp it; too much and its peaks are clipped flat, which spreads
# distortion over the whole spectrum. A tone whose peaks reach 80 % of
# full scale (20*log10(0.8) = -1.9 dBFS) uses nearly all of the range and
# leaves a margin for the level to wander.
#
# Two gains set that level: the transmitter's (TX1, an attenuation of 0
# to -89.75 dB in quarters) and the receiver's (RX1, 0 to 70 dB here, in
# whole dB), each receiver's its own, so that two pairs of different loss
# both reach the target. This module keeps the transmitter low and lets
# the receivers do the work:
#
# Safety. An AD936x receive input takes at most +2.5 dBm (its data sheet);
# more can damage it. The chip itself transmits up to about +8 dBm at a TX
# gain of 0 dB, and a board may add an amplifier behind it (the AntSDR
# E200's TX1 about 15 dB; the PlutoSky R2's are always on). Taking 20 dB
# as the worst case, TX1 at 0 dB could put about +28 dBm on the cable:
# over ten times the receiver's limit. At TX_GAIN_MAX, -40 dB, it is about
# -12 dBm, 14 dB below the limit, so a cable plugged straight from TX1
# into RX1, without the 10 dB attenuator, does no harm. These are
# estimates from the data sheet and the boards, not a measurement: an
# attenuator is still the right way to cable a transmitter to a receiver.
#
# The search. Start the receiver at its lowest gain (the safe end), play
# one packet, measure its peak, and move the receive gain by the error in
# dB, 20*log10(target / peak); a clipped reply says nothing of how far
# over it is, so step down 10 dB. Repeat until within 1 dB. Should even
# 0 dB of receive gain be too much (a short, loud path), the transmitter
# comes down by the rest; it never goes above TX_GAIN_MAX.

import math
from collections import namedtuple

import numpy as np

LEVEL_TARGET = 0.8                      # The peak wanted, as a share of full scale.
LEVEL_TOLERANCE_DB = 1.0                # Close enough to the target.
LEVEL_CLIPPED = 0.98                    # A peak this high was clipped.
LEVEL_CLIPPED_STEP_DB = -10.0           # The step down from a clipped peak.
LEVEL_ROUNDS = 12                       # Measurements before the search gives up.
LEVEL_QUIET = 1e-6                      # A peak below this is taken as this (no log of 0).
TX_GAIN_MAX = -40.0                     # dB: TX1's highest gain here, safe for RX1 (above).
TX_GAIN_MIN = -89.75                    # dB: the transmitter's lowest gain.
TX_GAIN_STEP = 0.25                     # dB: the transmitter's step.
RX_GAIN_MIN, RX_GAIN_MAX = 0, 70        # dB: the receive gains used, in whole dB.

# What the search found: the transmit gain in dB, the receive gains in dB
# and the peaks they gave (a share of full scale), one per channel, and
# whether every channel reached the target within the tolerance.
Levels = namedtuple("Levels", "tx_gain rx_gains peaks reached")


def peaks_of(stream, packet):
    """The peak magnitude of the reply to `packet` on each channel, a share
    of full scale: played twice (the first lets a gain just set settle),
    the second reply's second half measured (the first half holds the
    chip's filters starting up from the silence before the packet)."""
    stream.play_once(packet)
    reply = stream.play_once(packet)
    return np.atleast_1d(np.max(np.abs(reply[len(reply) // 2:]), axis=0)).astype(float)


def error_db(peak, target):
    """How far `peak` is from `target`, in dB of gain to add; a clipped
    peak a fixed step down."""
    if peak >= LEVEL_CLIPPED:
        return LEVEL_CLIPPED_STEP_DB
    return 20 * math.log10(target / max(peak, LEVEL_QUIET))


def set_gains(radio, tx_gain, rx_gains):
    """Both transmitters at `tx_gain`; each receiver at its own gain."""
    radio.tx.gain = tx_gain
    if len(rx_gains) == 1:
        radio.rx.gain = rx_gains[0]
    else:
        for channel, gain in enumerate(rx_gains, start=1):
            radio.rx.set_gain(gain, channel=channel)


def level(radio, stream, packet, target=LEVEL_TARGET):
    """The gains of `radio` set so that `packet`, played by `stream` (a
    DuplexStream of one or two channels), comes back with peaks at
    `target` of full scale on every channel; see search(). Returns
    Levels."""
    channels = 1 if np.ndim(packet) == 1 else np.shape(packet)[1]
    return search(radio, lambda: peaks_of(stream, packet), channels, target)


def level_received(radio, receiver, target=LEVEL_TARGET):
    """The gains of `radio` set so that what `receiver` (a Receiver)
    takes in, the chip's own tone, peaks at `target` of full scale on each
    of its channels; see search(). Returns Levels."""
    return search(radio, receiver.peaks, receiver.channels, target)


def search(radio, peaks, channels, target):
    """Each of `channels` receive gains searched from its lowest so that
    peaks() (one per channel, a share of full scale) reaches `target`; the
    transmit gain (one for both transmitters) at most TX_GAIN_MAX and
    lowered only when a receiver cannot go lower. Returns Levels;
    `reached` False when the target was out of reach (a weak or missing
    cable)."""
    tx_gain, rx_gains = TX_GAIN_MAX, [RX_GAIN_MIN] * channels
    set_gains(radio, tx_gain, rx_gains)
    found = peaks()
    for _ in range(LEVEL_ROUNDS):
        steps = [error_db(peak, target) for peak in found]
        if all(abs(step) <= LEVEL_TOLERANCE_DB for step in steps):
            break

        # Each receiver takes its step, within its range; what the
        # quietest-needing one cannot take downwards, the transmitter
        # does for all, in its quarter-dB steps.
        wanted = [gain + step for gain, step in zip(rx_gains, steps)]
        new_rx = [int(round(min(max(w, RX_GAIN_MIN), RX_GAIN_MAX))) for w in wanted]
        new_tx = tx_gain
        if min(wanted) < RX_GAIN_MIN:
            below = math.floor((min(wanted) - RX_GAIN_MIN) / TX_GAIN_STEP) * TX_GAIN_STEP
            new_tx = max(tx_gain + below, TX_GAIN_MIN)
        if (new_tx, new_rx) == (tx_gain, rx_gains):
            break                       # Every gain at its end: nowhere left to go.
        tx_gain, rx_gains = new_tx, new_rx
        set_gains(radio, tx_gain, rx_gains)
        found = peaks()
    reached = all(abs(error_db(peak, target)) <= LEVEL_TOLERANCE_DB for peak in found)
    return Levels(tx_gain, tuple(rx_gains), tuple(found), reached)
