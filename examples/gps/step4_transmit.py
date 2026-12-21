#
# step4_transmit.py: the satellites made anew, sent on TX1, RX1 and RX2 captured meanwhile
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
# The locked satellites, made anew from their FLL output as in step 3, go
# out on TX1 as one seamless signal for --transmit SECONDS, timed to the
# board's own sample counter, while RX1 (the real sky) and RX2 (TX1 heard
# back, by cable through an attenuator) are captured for step 5. Never on an
# antenna: it is a GPS signal on L1, which would jam or fool every
# receiver near.
#
# The signal is made 40 ms at a time, a data bit 0 and a data bit 1 of
# BIT ms each, chunk after chunk, back to back. Each satellite runs on
# without a seam: its carrier at one constant frequency, the FLL output's,
# each frame starting at exactly the phase the frame before ended with,
# and its code at one constant rate, its phase carried on likewise. The
# only sign changes are the data bits' (+1 to -1 at 20 ms, -1 to +1 at the
# next chunk), as a satellite's own.
#
# Early by the loop's delay. RX2 hears TX1 step 0's delay late; so each
# chunk is the sky as it will be that many samples after the counter it
# plays from: its carrier and code carried that much further, exactly, a
# fraction of a sample too. RX2 then hears the sky where step 2 has it.
#
# When. Each chunk plays from a frame's counter, the next chunk's right
# after the last one's end. The first starts TX_BEFORE ms after the first
# frame captured; each is sent when a frame arrives TX_MARGIN ms before its
# start, the safety margin for its packets to reach the board in time.
#
# How loud. Each satellite goes out at the amplitude RX1 hears it with,
# times TX_SCALE: one gain for every satellite and every sky, so that RX2,
# through the bench's attenuator, hears each about as strong as RX1 does.
# A chunk that would clip stops the run.
#
# The capture. A Memory hook (common/stream.py), subscribed by run.py
# before step 0, keeps every frame of RX1 and RX2 from the start to the end
# of the run, in memory: nothing is written while the board runs. Step 4's
# capture is a view of its frames: TX_BEFORE ms before the first chunk,
# the seconds of chunks and TX_AFTER ms after; step 4's own hook follows
# only the counters. Step 5 looks at the capture once the stream is off.
#
# What was sent. A run recorded with --record writes it beside its
# recording, PREFIX-COUNTER-rx12.json: the first chunk's start, the frames
# and the chunks sent, step 2's FLL output and its counter, and the samples
# sent early. A replay reads it back, so that step 5 compares RX2 with what
# was sent, as on the board.
#
# Replayed (a recording of RX1 and RX2), nothing is sent: the recording is
# kept to its end, and the chunks are found where RX2 holds them, by its
# level, which the .json, when there is one, must agree with. RX2 is noise alone until TX1 plays and after it stops, and the
# synthetic sky lifts its power clearly; the quietest frames (SKY_QUIET)
# give the noise's power, the loudest but a few (SKY_LOUD) the sky's, and
# halfway between them, in dB, is the line. The chunks are the first run of
# at least SKY_RUN frames above it.
#
# Fast enough. A chunk must be made before the one before it has played.
# Each satellite's carrier over one frame, exp(j * 2*pi * f * n / rate),
# is made once, exactly, since f never changes; each frame of it is that
# times one complex number, exp(j * phase), the phase carried on. Each
# satellite's chips are laid out three times over, so a frame's code is
# one gather from one flat table, for all satellites at once, as in step
# 2 (but in float64: float32 would put a chip on its neighbour sample now
# and then). Measured: about 8 ms a 40 ms chunk for 12 satellites.
#
# No shaping of the chips or bits: they stay rectangular, as a satellite
# sends them. The board's transmit filters band-limit them as a
# satellite's own filters do; at 4.004 samples a chip, the chip edges
# fall at ever different fractions of a sample, so their timing averages
# out over a code period.

import json
import math
import os
import re
import threading
import time
from collections import namedtuple

import numpy as np

import helpers
from common.stream import STREAM_RAW

# What step 4 hands on to step 5: the counter of the capture's first frame;
# its frames, (frames, FRAME, 2, 2) int16, each instant RX1 and RX2, each I
# and Q (a two-channel .cs16 recording's layout); the first chunk's start,
# the frames of chunks and the chunks sent (0 in a replay); what they were
# made from, step 2's FLL output and its counter; and the samples they were
# sent early by, step 0's delay (0: none).
Capture = namedtuple("Capture", "first frames start length chunks outputs counter early")

# What was sent, as written beside a recording and read back: Capture's
# fields of it.
Sent = namedtuple("Sent", "start length chunks outputs counter early")

SKY_QUIET, SKY_LOUD = 1, 95             # Percentiles of RX2's frame powers: its noise, and the sky's.
SKY_RUN = 1000                          # Frames above the line, one after the other, at least: the chunks.
SKY_BLOCK = 1000                        # Frames whose power is taken at a time.


class Transmitter:
    """The satellites of step 2's FLL output, made anew chunk by chunk and
    sent on TX1, timed to the board's sample counter."""

    def __init__(self, config):
        """Only the configuration: everything else comes with begin()."""
        self.config = config

    def begin(self, outputs, counter, early=0.0):
        """Each satellite of `outputs` (step 2's FLL output, at `counter`):
        its state, its frame of carrier and its chips; each chunk to be the
        sky `early` samples after its start."""
        c = self.config
        n = np.arange(c.FRAME)
        self.outputs, self.counter, self.early = outputs, counter, early
        self.frequency = np.array([o.frequency for o in outputs])
        self.code_rate = np.array([o.code_rate for o in outputs])
        self.phase = np.array([o.phase for o in outputs])
        self.code_phase = np.array([o.code_phase for o in outputs])
        self.amplitude = np.array([o.amplitude for o in outputs])
        self.carrier = np.exp(2j * np.pi * self.frequency[:, None] * n / c.RATE).astype(np.complex64)
        self.chips = np.concatenate([np.tile(helpers.ca_chips(o.prn), 3) for o in outputs] or [[]]).astype(np.float32)
        self.rows = (3 * c.CODE_LENGTH * np.arange(len(outputs))).astype(np.int32)[:, None]
        self.n = n

    def chunk(self, start):
        """The 40 ms to play from the board's counter `start` on: the sky
        from `early` samples after it, every satellite carried on to there
        first; the state then at the chunk's end. complex64, each
        satellite at its amplitude times TX_SCALE; ValueError for a chunk
        beyond full scale."""
        c, n = self.config, self.config.FRAME
        frames = 2 * c.BIT

        # Carried on from the state's instant to the chunk's start, early.
        skip = (start + self.early - self.counter) / c.RATE
        self.phase = (self.phase + 2 * math.pi * self.frequency * skip) % (2 * math.pi)
        self.code_phase = (self.code_phase + self.code_rate * skip) % c.CODE_LENGTH

        out = np.empty(frames * n, np.complex64)
        for k in range(frames):
            bit = 1.0 if k < c.BIT else -1.0                    # Data bit 0 is sent as +1, 1 as -1.
            # In float64: float32 would put a chip on its neighbour sample now and then.
            position = (self.code_phase + c.CODE_LENGTH)[:, None] + self.n * (self.code_rate / c.RATE)[:, None]
            code = self.chips.take(np.floor(position).astype(np.int32) + self.rows)
            weight = (bit * self.amplitude * np.exp(1j * self.phase)).astype(np.complex64)[:, None]
            out[k * n:(k + 1) * n] = (weight * self.carrier * code).sum(axis=0)
            self.phase = (self.phase + 2 * math.pi * self.frequency * n / c.RATE) % (2 * math.pi)
            self.code_phase = (self.code_phase + self.code_rate * n / c.RATE) % c.CODE_LENGTH
        self.counter = start + self.early + frames * n

        out *= np.float32(c.TX_SCALE)
        peak = max(np.abs(out.real).max(), np.abs(out.imag).max(), 0.0)
        if peak > 1:
            raise ValueError(f"the synthetic sky's peak is {peak:.2f} of full scale, it would clip: "
                             f"lower TX_SCALE in config.py")
        return out

    def run(self, sky, memory, outputs, counter, seconds, early=0.0):
        """The satellites of `outputs` (step 2's FLL output, at `counter`)
        sent on the stream `sky`'s transmitter, chunk after chunk for
        `seconds`, `early` samples early, while `memory` (a Memory hook,
        subscribed before) keeps RX1 and RX2: every second a line of
        figures; the Capture, its frames a view of memory's."""
        c, n = self.config, self.config.FRAME
        length = 2 * c.BIT * n                                  # A chunk's samples.
        margin = c.TX_MARGIN * n
        chunks = seconds * 1000 // (2 * c.BIT)
        count = c.TX_BEFORE + seconds * 1000 + c.TX_AFTER       # Frames captured.
        self.begin(outputs, counter, early)
        frames = {"first": None, "latest": None}
        due, captured = threading.Event(), threading.Event()

        def hook(frame_counter, samples):
            # Only the counters: memory keeps the frames.
            if frames["first"] is None:
                frames["first"] = frame_counter
            if frame_counter >= frames["first"] + (count - 1) * n:
                captured.set()
            frames["latest"] = frame_counter
            due.set()

        sky.subscribe(hook, STREAM_RAW)                         # Raw: no complex frame made for it.
        try:
            sky.wait(due)
            first = frames["first"]
            start = first + c.TX_BEFORE * n                     # The first chunk's start.
            slowest, least, reported, width = 0.0, float("inf"), time.monotonic(), 0
            for sent in range(1, chunks + 1):
                at = start + (sent - 1) * length
                began = time.perf_counter()
                samples = self.chunk(at)
                slowest = max(slowest, time.perf_counter() - began)
                # Cleared, then the counter looked at: a signal set before
                # the look is dropped, one set after it wakes the wait.
                while True:
                    due.clear()
                    if frames["latest"] >= at - margin:
                        break
                    sky.wait(due)                               # Ended raises here, if the sky ends first.
                least = min(least, (at - frames["latest"] - n) / c.RATE)   # From the latest frame's end.
                sky.transmit(samples, at)
                if time.monotonic() - reported >= 1 or sent == chunks:
                    # One line, written over each second (a carriage return,
                    # padded to the longest yet); the last one stays.
                    line = (f"    {sent:5d} chunks sent, the latest from counter {at}, "
                            f"lead at least {1e3 * least:.1f} ms, built in at most {1e3 * slowest:.1f} ms, "
                            f"ring {sky.free // 1024} KB free")
                    width = max(width, len(line))
                    print(line.ljust(width), end="\n" if sent == chunks else "\r", flush=True)
                    reported, least, slowest = time.monotonic(), float("inf"), 0.0
            sky.wait(captured)
        finally:
            sky.unsubscribe(hook)
        return Capture(first, memory.frames(first, count), start, seconds * 1000, chunks, outputs, counter, early)

    def find(self, sky, memory, outputs, counter, sent=None):
        """Replayed: the recording kept by `memory` (subscribed before) to
        its end; the chunks found on RX2 by its level, or, with `sent` (the
        recording's Sent, load_sent()), where it says they were, checked
        against RX2's level. The Capture, with what was sent when known;
        None when the chunks are nowhere, or too near the recording's ends."""
        c, n = self.config, self.config.FRAME
        sky.wait()                                              # The recording to its end.
        found = self.on_rx2(memory)
        if sent is None:
            if found is None:
                return None
            sent = Sent(*found, 0, outputs, counter, 0.0)       # Nothing known of what was sent.
        else:
            agree = "where RX2's level has them" if found == sent[:2] else \
                "but RX2's level has them elsewhere" if found else "but RX2's level shows none"
            print(f"    what was sent, from the recording's .json: {sent.chunks} chunks, "
                  f"{sent.length} ms from counter {sent.start}, {agree}")
        begin = (sent.start - memory.first) // n                # The first chunk's frame in memory.
        if begin < c.TX_BEFORE or begin + sent.length + c.TX_AFTER > memory.kept:
            print(f"    the chunks from frame {begin} for {sent.length} ms: too near the recording's ends")
            return None
        first = sent.start - c.TX_BEFORE * n
        return Capture(first, memory.frames(first, c.TX_BEFORE + sent.length + c.TX_AFTER), *sent)

    def on_rx2(self, memory):
        """Where the chunks are on RX2 of what `memory` kept, by its level:
        (the first chunk's counter, the frames of chunks), or None when RX2
        holds no run of SKY_RUN frames above the line."""
        c, n = self.config, self.config.FRAME
        rx2 = memory.pairs[:memory.kept, :, 1]                  # RX2's frames, int16 I and Q.
        power = np.concatenate([np.square(rx2[k:k + SKY_BLOCK], dtype=np.float32).sum(axis=(1, 2))
                                for k in range(0, len(rx2), SKY_BLOCK)])
        quiet, loud = np.percentile(power, (SKY_QUIET, SKY_LOUD))
        above = power > np.sqrt(quiet * loud)                   # Halfway between them, in dB.

        # The first frame from which SKY_RUN frames in a row are above the
        # line, and the first below it after that: whole chunks between.
        runs = np.flatnonzero(np.convolve(above, np.ones(SKY_RUN, int), "valid") == SKY_RUN)
        if not len(runs):
            print("    no synthetic sky on RX2: no run of frames above its noise")
            return None
        begin = int(runs[0])
        below = np.flatnonzero(~above[begin:])
        frames = round((int(below[0]) if len(below) else len(above) - begin) / (2 * c.BIT)) * 2 * c.BIT
        start = memory.first + begin * n
        print(f"    the chunks found on RX2: {frames} ms from counter {start}, "
              f"{10 * np.log10(loud / quiet):.1f} dB above its noise")
        return start, frames


def sent_path(recording):
    """The .json of what was sent, beside the recording at `recording`."""
    return re.sub(r"\.cs16$", ".json", str(recording))


def save_sent(capture, recording):
    """What `capture` says was sent, written beside the recording at
    `recording`: the .json's path."""
    sent = Sent(*capture[2:])
    fields = {**sent._asdict(), "outputs": [o._asdict() for o in sent.outputs]}
    path = sent_path(recording)
    with open(path, "w") as f:
        json.dump(fields, f, indent=1)
        f.write("\n")
    return path


def load_sent(recording):
    """What was sent, the Sent read from beside the recording at
    `recording`; None without a .json there."""
    path = sent_path(recording)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        fields = json.load(f)
    outputs = fields.pop("outputs")
    output = namedtuple("Output", outputs[0]) if outputs else None     # Step 2's Output, by its fields.
    return Sent(**fields, outputs=[output(**o) for o in outputs])
