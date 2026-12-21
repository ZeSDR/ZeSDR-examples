#
# step5_compare.py: RX2 against what was sent, and against RX1, offline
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
#
# Step 4 captured RX1, the real sky, and RX2, the synthetic sky that TX1
# sent, heard back by cable through an attenuator: one clock, one sample
# counter for both. With the stream off, step 5 takes its time over them:
#
#   1. Is the synthetic sky there, and only while it was sent? Step 1's
#      search over RX2's TX_BEFORE ms before the first chunk, its first
#      100 ms of chunks, and its TX_AFTER ms after the last: the
#      satellites sent in the middle one, none in the others, as TX1 plays
#      nothing (zeros) while no packet is due.
#   2. Each channel followed through the chunks by step 2's loops
#      (Tracking.follow()), from step 1's search of its first 100 ms, frame
#      by frame, as fast as it goes: each satellite's frequency, code phase
#      and prompt, every frame.
#   3. The comparison, a second at a time, once the loops have settled;
#      worked out first (compare()), then printed as one table (report()):
#        - RX2 against the sky step 2 handed on: its code phase at a
#          counter, less RX2's there, is how late RX2 hears it. Step 4 sent
#          it early by step 0's loop delay, so what is left should be 0,
#          and in any case one constant, the same for every satellite and
#          every second: then the chunks play where their counters say. It
#          plus what step 4 sent early is the delay from TX1 to RX2;
#        - RX2's Doppler against the frequency sent: the same, as one
#          oscillator makes both TX and RX;
#        - RX1 against RX2, the real sky against the synthetic one: a delay
#          apart at first, they drift apart as the real satellites move on
#          while the synthetic sky stays as step 2 left it. Shown, not an
#          error;
#        - how strong RX2 hears each satellite against RX1: their prompts'
#          signal power, the noise left out, over all the seconds. About
#          0 dB when TX_SCALE fits the bench;
#        - RX2's data bits: the prompt turns over (one prompt's dot product
#          with the one before negative) at each 20 ms bit edge, which
#          falls at the chunks' starts plus the delay.
#
# Replayed, nothing was sent here: what was sent comes from the .json that
# a recorded run wrote beside its recording (step 4). Without one, the
# comparison with what was sent is left out; RX1 against RX2 stays.

from collections import namedtuple

import numpy as np
from zesdr_client.iq import IQ_FULL_SCALE

import helpers

# RX2's region before, at the start of and after the chunks: its name, its
# level (rms, full scale 1) and the PRNs step 1 finds there.
Region = namedtuple("Region", "name rms found")

# A satellite on RX2 compared: its Doppler on RX2, sent and on RX1 (None:
# not sent, or not on RX1); how late RX2 has it against the sky step 2
# handed on, in samples, each second's (what step 4 sent early not undone);
# RX1's code phase less RX2's, in samples, in the first and last second;
# where its bits turn over, in ms after a chunk's start, how many times
# there and elsewhere, and how many bit edges there were; and how strong RX2
# has it against RX1, in dB (None: not on RX1).
Compared = namedtuple("Compared", "prn doppler sent real delays apart bit_at bits_there bits_elsewhere edges "
                                   "level")

# The comparison's table: each column's heading and its width, the text
# ending there; then BITS_GAP spaces and the bit edges, left aligned.
COLUMNS = (("PRN", 7), ("sent (Hz)", 12), ("RX2 (Hz)", 11), ("RX1 (Hz)", 11), ("RX2 late (samples)", 21),
           ("spread", 9), ("RX1-RX2 1st s", 16), ("last s", 9), ("RX2/RX1 (dB)", 15))
BITS_GAP = 5

BLOCK = 1000                            # Frames made complex at a time while following a channel.


def row(cells, bits):
    """A line of the table: each of `cells` ending where its column does,
    then `bits`."""
    return ("".join(f"{text:>{width}s}" for text, (_, width) in zip(cells, COLUMNS)) + " " * BITS_GAP + bits).rstrip()


def shown(value, spec):
    """`value` as `spec` formats it; "-" for None."""
    return "-" if value is None else format(value, spec)


def strength(prompts):
    """A satellite's signal power in its `prompts` (complex, a frame
    each), the noise left out: with M2 and M4 the mean of |P|^2 and of
    |P|^4, sqrt(2 * M2^2 - M4), as step 2's C/N0 has it."""
    power = np.abs(prompts) ** 2
    return float(np.sqrt(max(2 * power.mean() ** 2 - (power ** 2).mean(), 0.0)))


def wrap(chips, length):
    """Code phase differences into -length/2 .. length/2 chips."""
    return (np.asarray(chips) + length / 2) % length - length / 2


class Comparison:
    """RX1 and RX2 of a Capture, followed and compared."""

    def __init__(self, config, acquisition, tracking):
        """Takes step 1's Acquisition and step 2's Tracking, used again here."""
        self.config, self.acquisition, self.tracking = config, acquisition, tracking

    def samples(self, capture, channel, first, count):
        """`count` frames of `channel` (1: RX1, 2: RX2) from the capture's
        frame `first` on, complex64 at full scale 1, one after the other."""
        x = capture.frames[first:first + count, :, channel - 1].astype(np.float32)
        return ((x[..., 0] + 1j * x[..., 1]) / IQ_FULL_SCALE).astype(np.complex64).reshape(-1)

    def run(self, capture):
        """The whole comparison, reported as it goes: (RX2's Regions, each
        satellite's Compared)."""
        c = self.config
        begin = (capture.start - capture.first) // c.FRAME      # The first chunk's frame.
        end = begin + capture.length
        regions = self.regions(capture, begin, end)
        print("each channel followed through the chunks, offline:")
        rx1, rx2 = (self.follow(capture, channel, begin, end) for channel in (1, 2))
        compared = self.compare(capture, rx1, rx2)
        self.report(compared, capture)
        return regions, compared

    # 1: is the synthetic sky on RX2, and only while it was sent?

    def regions(self, capture, begin, end):
        """Step 1's search over RX2 before the first chunk, over the
        chunks' first FRAMES frames and after the last: each Region,
        printed as it is found."""
        c = self.config
        print("is the synthetic sky on RX2, and only while it was sent?")
        regions = []
        for name, first, count in (("before the first chunk", 0, c.TX_BEFORE),
                                   ("the first 100 ms of chunks", begin, c.FRAMES),
                                   ("after the last chunk", end, c.TX_AFTER)):
            x = self.samples(capture, 2, first, count)
            rms, _ = helpers.levels(x)
            found = [p.prn for p in self.acquisition.search(x) if p.present]
            regions.append(Region(name, rms, found))
            print(f"    {name:28s} level {100 * rms:5.2f} % rms   {len(found):2d} found "
                  f"{' '.join(f'G{prn:02d}' for prn in found)}".rstrip())
        return regions

    # 2: each channel followed through the chunks.

    def follow(self, capture, channel, begin, end):
        """`channel` from frame `begin` to `end`: step 1's search of its
        first FRAMES frames, then step 2's loops on every frame; the Track."""
        c = self.config
        peaks = [p for p in self.acquisition.search(self.samples(capture, channel, begin, c.FRAMES)) if p.present]
        frames = (frame for block in range(begin, end, BLOCK)
                  for frame in self.samples(capture, channel, block, min(BLOCK, end - block)).reshape(-1, c.FRAME))
        track = self.tracking.follow(peaks, capture.first + begin * c.FRAME, frames)
        print(f"    RX{channel}: {len(peaks)} satellites followed for {end - begin} ms")
        return track

    # 3: each satellite on RX2 compared, from SETTLED ms on, a second at a time.

    def compare(self, capture, rx1, rx2):
        """Each satellite on RX2 against what was sent (when it was) and
        against RX1: its Compared."""
        c = self.config
        seconds = [slice(max(s * c.SECOND, c.SETTLED), (s + 1) * c.SECOND)
                   for s in range(len(rx2.counters) // c.SECOND)]
        sent = {o.prn: o for o in capture.outputs} if capture.chunks else {}
        out = []
        for j, prn in enumerate(rx2.prns):
            o, i = sent.get(prn), rx1.prns.index(prn) if prn in rx1.prns else None
            out.append(Compared(
                prn, self.doppler(rx2, j), None if o is None else o.frequency,
                None if i is None else self.doppler(rx1, i),
                None if o is None else self.late(capture, o, rx2, j, seconds),
                None if i is None else self.apart(rx1, i, rx2, j, seconds),
                *self.bits(capture, rx2, j),
                None if i is None else self.level(rx1, i, rx2, j)))
        return out

    def doppler(self, track, k):
        """Satellite `k`'s Doppler on `track`: the median of its frequencies."""
        return float(np.median(track.frequency[self.config.SETTLED:, k]))

    def late(self, capture, o, rx2, j, seconds):
        """How late RX2 has satellite `j` against `o`, the FLL output it was
        sent from: the code phase step 4 put in at each frame's end, less
        RX2's there, in samples; each second's mean."""
        c = self.config
        skip = (rx2.counters - capture.counter) / c.RATE        # Seconds on from the FLL output.
        sent = o.code_phase + o.code_rate * skip
        lag = wrap(sent - rx2.code_phase[:, j], c.CODE_LENGTH) * c.RATE / c.CHIP_RATE
        return np.array([lag[s].mean() for s in seconds])

    def apart(self, rx1, i, rx2, j, seconds):
        """RX1's code phase less RX2's, in samples, in the first and in the
        last second."""
        c = self.config
        apart = wrap(rx1.code_phase[:, i] - rx2.code_phase[:, j], c.CODE_LENGTH) * c.RATE / c.CHIP_RATE
        return float(apart[seconds[0]].mean()), float(apart[seconds[-1]].mean())

    def level(self, rx1, i, rx2, j):
        """How strong RX2 has the satellite against RX1: their signal powers'
        ratio, in dB; None when either has none."""
        settled = self.config.SETTLED
        one, two = strength(rx1.prompt[settled:, i]), strength(rx2.prompt[settled:, j])
        return float(10 * np.log10(two / one)) if one > 0 and two > 0 else None

    def bits(self, capture, rx2, j):
        """Where satellite `j`'s prompt on RX2 turns over (one prompt's dot
        product with the one before negative): (the ms after a chunk's 20 ms
        mark where it does most often, how often there, how often elsewhere,
        the bit edges there were); the first None when it never does."""
        c = self.config
        p = rx2.prompt[:, j]
        turns = np.flatnonzero((p[1:] * np.conj(p[:-1])).real < 0) + 1
        at = ((rx2.counters[turns] - c.FRAME - capture.start) // c.FRAME) % c.BIT
        edges = len(rx2.counters) // c.BIT - 1
        if not len(turns):
            return None, 0, 0, edges
        most = int(np.bincount(at, minlength=c.BIT).argmax())
        return most, int(np.sum(at == most)), int(np.sum(at != most)), edges

    def report(self, compared, capture):
        """The table of every satellite compared; then RX2's delay over all
        satellites and seconds, and its level against RX1."""
        print("\n" + row([heading for heading, _ in COLUMNS], "bit edges"))
        for x in compared:
            bits = "-" if x.bit_at is None else f"{x.bits_there}/{x.edges} at +{x.bit_at} ms" \
                + (f", {x.bits_elsewhere} elsewhere" if x.bits_elsewhere else "")
            print(row([f"G{x.prn:02d}", shown(x.sent, "+.1f"), shown(x.doppler, "+.1f"), shown(x.real, "+.1f"),
                       shown(None if x.delays is None else x.delays.mean(), ".3f"),
                       shown(None if x.delays is None else np.ptp(x.delays), ".3f"),
                       shown(x.apart[0] if x.apart else None, ".3f"), shown(x.apart[1] if x.apart else None, ".3f"),
                       shown(x.level, "+.1f")], bits))

        delays = [x.delays for x in compared if x.delays is not None]
        if delays:
            every = np.concatenate(delays)
            mean = every.mean()
            print(f"\nRX2 late: {mean:.3f} samples ({1e9 * mean / self.config.RATE:.1f} ns), every satellite and "
                  f"second within {np.abs(every - mean).max():.3f} samples of it; sent {capture.early:.3f} samples "
                  f"early, so the delay TX1 -> RX2 is {mean + capture.early:.3f} samples")
        levels = [x.level for x in compared if x.level is not None]
        if levels:
            print(f"RX2 hears the satellites {np.median(levels):+.1f} dB as strong as RX1 (median; "
                  f"{min(levels):+.1f} to {max(levels):+.1f} dB)")
