#
# step2_tracking.py: each satellite found, followed millisecond by millisecond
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
# Acquisition answers a coarse question: which code phase, to a quarter
# chip, and which 250 Hz Doppler bin. Tracking keeps a local copy of each
# satellite's code and carrier in step with the received signal, one
# millisecond after the other, and finds its Doppler to about a Hz (Kaplan
# & Hegarty, "Understanding GPS/GNSS", chapter 8; the loops and their
# constants are those of gnss-acq, bare-metal-gps). The carrier is held by
# a frequency loop alone: it keeps the frequency, not the phase, which
# this example does not need.
#
# Every millisecond, one frame from the stream, for all satellites at once
# (a row each, so that the frame's work is a few array operations):
#
#   1. Carrier wipe-off: times the conjugate of each satellite's local
#      carrier, whose phase runs on from millisecond to millisecond. A
#      right frequency turns the satellite's carrier into a phase that
#      stands still.
#   2. Code wipe-off, three times: times the local code on time (prompt),
#      half a chip ahead (early) and half a chip behind (late). Where the
#      satellite sent -1, the code negates it back, so the millisecond adds
#      up.
#   3. Three sums, E, P and L. P, the prompt, is one complex number a
#      millisecond: the satellite's signal, despread.
#   4. The code loop (DLL): the code rate follows the carrier's Doppler
#      (1.023 MHz / 1575.42 MHz of it, the code and the carrier come from
#      one clock), and when the local code lags, the early sum is the
#      stronger: 0.5 * (|E| - |L|) / (|E| + |L|) estimates the error in
#      chips, and DLL_GAIN of it corrects the code phase.
#   5. The frequency loop (FLL): the angle between two prompts is 2*pi
#      times the frequency error times 1 ms, and FLL_GAIN of that error
#      corrects the frequency. One prompt times the conjugate of the last
#      has that angle, plus half a turn when a data bit flipped: its real
#      part is negative then, and times that real part it is turned back.
#
# Tracking goes on until every satellite is locked, or for LOCK_LIMIT
# milliseconds at most. Then it lets go of the stream and hands each locked
# satellite's FLL output on, as the loops leave it: no history.
#
# Speed. Live, a frame's work must take well under its millisecond. Two
# things keep it small. The carrier is the product of two rows of tables
# made once, one every 100 Hz and one for the 0 to 99 Hz in between, so the
# oscillator runs at the loop's frequency rounded to a whole Hz: at most
# 0.5 Hz off, 0.2 degrees in a millisecond. And the three codes come from
# one floor: floor(2 * code phase) counts half chips, and the prompt's chip
# is half of it, the early chip half of it plus one, the late chip half of
# it minus one (each rounded down, a shift of the bits). Each satellite's
# chips are laid out four times over and the code phase counted from the
# second copy: a frame starts anywhere in that copy and runs on by a little
# more than one code, the early chip half a chip further, so every index
# stays within the copies and none needs wrapping at 1023 within a frame.
# All satellites' chips sit in one flat table, a row's start added to its
# indices. Measured: about 0.6 ms a frame for 12 satellites.

import math
import threading
from collections import namedtuple

import numpy as np

import helpers

# A satellite's FLL output, as the loops leave it after the last frame:
# its PRN, its frequency (Hz: the median of the last LOCK_WINDOW ms, steadier
# than the loop's last value, which noise jerks by a Hz or two) and the code
# rate that follows it (chips a second), its carrier phase (rad) and code
# phase (chips) at the next frame's start, and its amplitude (full scale 1),
# over the last LOCK_WINDOW ms, the noise left out (its Summary's).
Output = namedtuple("Output", "prn frequency code_rate phase code_phase amplitude")

# A satellite's summary over the last LOCK_WINDOW milliseconds: its PRN,
# its Doppler from acquisition and from tracking (the median of the loop's
# frequencies), their spread (the frequencies' median distance from it),
# whether that makes it locked, its C/N0 (dB-Hz) and its amplitude (full
# scale 1).
Summary = namedtuple("Summary", "prn acquired doppler spread locked cn0 amplitude")

# Satellites followed offline (follow()): their PRNs, and for every frame
# the counter of its end (where the code phases hold) and each satellite's
# frequency (Hz), code phase (chips) and prompt, a row a frame.
Track = namedtuple("Track", "prns counters frequency code_phase prompt")

TABLE_STEP = 100                        # Hz between the coarse table's rows; the fine table has as many.
COPIES = 4                              # Each satellite's chips laid out this many times over.


class Tracking:
    """The carrier and code loops of every satellite found, a row each."""

    def __init__(self, config):
        """The carrier tables, made once: a row every TABLE_STEP Hz across
        and beyond the search, and a row for each whole Hz in between."""
        self.config = config
        n = np.arange(config.FRAME)
        self.n, self.n32 = n, n.astype(np.float32)
        self.coarse_hz = np.arange(config.DOPPLER_MIN - 1000, config.DOPPLER_MAX + 1000 + 1, TABLE_STEP)
        self.coarse = np.conj(helpers.carrier(0, self.coarse_hz, config.RATE, config.FRAME))
        self.fine = np.conj(helpers.carrier(0, np.arange(TABLE_STEP), config.RATE, config.FRAME))

    def run(self, sky, peaks, counter):
        """Every Peak that crosses the threshold, tracked on the stream `sky`
        from its next frame on, its search having begun at `counter`, until
        all are locked or LOCK_LIMIT ms have passed: (each locked one's
        Output, each one's Summary, the counter of the frame after the last
        tracked)."""
        self.begin([p for p in peaks if p.present], counter)
        sky.subscribe(self.on_frame)
        try:
            sky.wait(self.done)
        finally:
            sky.unsubscribe(self.on_frame)
        summaries = self.summaries()
        c = self.config
        outputs = [Output(s.prn, s.doppler, c.CHIP_RATE * (1 + s.doppler / c.L1), float(self.phase[k]),
                          float(self.code_phase[k]), s.amplitude)
                   for k, s in enumerate(summaries) if s.locked]
        return outputs, summaries, self.next_counter

    def follow(self, peaks, counter, frames):
        """The Peaks `peaks`, found in a search from `counter` on, followed
        offline through `frames` (complex64, a frame each, the first at
        `counter`), as fast as they come and never done (step 5): the
        Track, every frame's state."""
        self.begin(peaks, counter, endless=True)
        n = self.config.FRAME
        frequency, code_phase, prompt = [], [], []
        for k, frame in enumerate(frames):
            self.on_frame(counter + k * n, frame)
            frequency.append(self.frequency.copy())
            code_phase.append(self.code_phase.copy())
            prompt.append(self.previous)
        count, rows = len(frequency), len(peaks)
        return Track([p.prn for p in peaks], counter + (np.arange(count) + 1) * n,
                     np.reshape(frequency, (count, rows)), np.reshape(code_phase, (count, rows)),
                     np.reshape(prompt, (count, rows)))

    def begin(self, peaks, counter, endless=False):
        """The channels' rows for `peaks`, whose search began at `counter`;
        `endless`, never done, for as many frames as come (follow())."""
        c = self.config
        self.peaks, self.searched = peaks, counter
        self.prns = np.array([p.prn for p in peaks])
        # Each satellite's chips four times over, all in one flat table; a
        # row's start, in half chips, to add to its half-chip indices.
        self.chips = np.concatenate([np.tile(helpers.ca_chips(p.prn), COPIES) for p in peaks] or [[]]).astype(np.float32)
        self.rows = (2 * COPIES * c.CODE_LENGTH * np.arange(len(peaks))).astype(np.int32)[:, None]
        self.frequency = np.array([p.doppler for p in peaks], float)
        self.phase = np.zeros(len(peaks))
        self.code_phase = None                                  # Set at the first frame: the latch.
        self.code_rate = np.zeros(len(peaks))
        self.previous = np.zeros(len(peaks), complex)
        self.frequencies = np.zeros((len(peaks), c.LOCK_WINDOW))   # The last LOCK_WINDOW ms, a ring.
        self.powers = np.zeros((len(peaks), c.LOCK_WINDOW))
        self.ms, self.done, self.next_counter, self.endless = 0, threading.Event(), counter, endless
        if not peaks:
            self.done.set()

    def on_frame(self, counter, samples):
        """The hook: one frame, every satellite's loops one step on; none
        once done, so the FLL output is the loops' state as they decided."""
        if self.done.is_set():
            return
        c, n = self.config, self.config.FRAME
        t = n / c.RATE                                          # One frame: 1 ms.

        # The latch, at the first frame tracked. Acquisition's sample k says
        # the code started k samples into the frame at `searched`, so there
        # the code stood k samples' worth of chips before chip 0; from there
        # it ran on at the acquired Doppler's code rate to this frame.
        if self.code_phase is None:
            rate = c.CHIP_RATE * (1 + self.frequency / c.L1)
            start = np.array([-p.sample * c.CHIP_RATE / c.RATE for p in self.peaks])
            self.code_phase = (start + (counter - self.searched) * rate / c.RATE) % c.CODE_LENGTH

        # 1: the carrier, at the frequency rounded to a whole Hz, from the tables.
        hz = np.clip(np.rint(self.frequency), self.coarse_hz[0], self.coarse_hz[-1] + TABLE_STEP - 1)
        row = ((hz - self.coarse_hz[0]) // TABLE_STEP).astype(int)
        wipe = self.coarse[row] * self.fine[(hz - self.coarse_hz[row]).astype(int)]
        baseband = samples * wipe * np.exp(-1j * self.phase).astype(np.complex64)[:, None]

        # 2 and 3: the codes, from one floor of twice the code phase (in the
        # second copy of the chips), and the sums.
        self.code_rate = c.CHIP_RATE * (1 + hz / c.L1)         # The code follows the carrier.
        position = (self.code_phase + c.CODE_LENGTH).astype(np.float32)[:, None] \
            + self.n32 * (self.code_rate / c.RATE).astype(np.float32)[:, None]
        half = np.floor(2 * position).astype(np.int32) + self.rows
        early, prompt, late = ((baseband * self.chips.take((half + shift) >> 1)).sum(axis=1)
                               for shift in (1, 0, -1))

        # 4: the code moves on at its rate, the code loop corrects it.
        error = 0.5 * (np.abs(early) - np.abs(late)) / np.maximum(np.abs(early) + np.abs(late), 1e-30)
        self.code_phase = (self.code_phase + n * self.code_rate / c.RATE + c.DLL_GAIN * error) % c.CODE_LENGTH

        # The carrier's phase moves on at the frequency of this millisecond.
        self.phase = (self.phase + 2 * math.pi * hz * t) % (2 * math.pi)

        # 5: the frequency loop, from the angle between this prompt and the
        # last. Times the turn's real part, not its sign: the first frame, and
        # one of lost packets (zeros), then give an angle of 0, never of pi.
        turn = prompt * np.conj(self.previous)                  # Its angle: the turn in 1 ms.
        angle = np.angle(turn * turn.real)                      # Bit flips turned back.
        self.frequency += c.FLL_GAIN * angle / (2 * math.pi * t)
        self.previous = prompt

        # The last LOCK_WINDOW ms, for the lock and the report; done when all lock.
        self.frequencies[:, self.ms % c.LOCK_WINDOW] = self.frequency
        self.powers[:, self.ms % c.LOCK_WINDOW] = np.abs(prompt) ** 2
        self.ms += 1
        self.next_counter = counter + n
        if self.endless:
            return
        if self.ms >= c.SETTLED + c.LOCK_WINDOW and np.all(self.spreads() < c.LOCKED) or self.ms >= c.LOCK_LIMIT:
            self.done.set()

    def spreads(self):
        """Every satellite's spread at once: its frequencies' median
        distance from their median, over the last LOCK_WINDOW ms."""
        frequencies = self.frequencies[:, :min(self.ms, self.config.LOCK_WINDOW)]
        return np.median(np.abs(frequencies - np.median(frequencies, axis=1, keepdims=True)), axis=1)

    # What a track tells, over the last LOCK_WINDOW ms:
    #
    #   - the Doppler, to about a Hz: the median of the frequency loop's
    #     frequencies. Noise jerks the loop by a few Hz from one millisecond
    #     to the next, by tens of Hz for a weak satellite; the median, unlike
    #     the mean, is not pulled by those jerks;
    #   - whether it is locked: the frequencies' median distance from their
    #     median, their spread. A loop that holds a satellite stays within a
    #     few Hz of it; a loop that holds nothing chases the noise in a
    #     random walk, which strays the further the longer it is watched:
    #     over LOCK_WINDOW, 300 ms, at least 18 Hz in every track of pure
    #     noise measured, where satellites stayed within 6 Hz. Under LOCKED
    #     Hz, the satellite counts as locked;
    #   - the carrier to noise density C/N0, from the prompts' power alone
    #     (their phase is not held): with M2 and M4 the mean of |P|^2 and of
    #     |P|^4, the signal's power is sqrt(2 * M2^2 - M4) and the noise's
    #     the rest of M2. Their ratio is the signal to noise of one
    #     millisecond, and C/N0 that times 1000 (in dB, + 30);
    #   - the amplitude, from the same signal power: a prompt sums FRAME
    #     samples, so its signal is amplitude * FRAME, and the amplitude
    #     sqrt(signal) / FRAME. Over 300 ms, not from one prompt, whose
    #     noise would move it by a dB or two, and push it up on average.

    def summaries(self):
        """Every satellite's Summary over the last LOCK_WINDOW ms (or as
        many as there are)."""
        c = self.config
        filled = min(self.ms, c.LOCK_WINDOW)
        out = []
        for k, peak in enumerate(self.peaks):
            frequency, power = self.frequencies[k, :filled], self.powers[k, :filled]
            doppler = float(np.median(frequency))
            spread = float(np.median(np.abs(frequency - doppler)))
            m2, m4 = power.mean(), (power ** 2).mean()
            signal = math.sqrt(max(2 * m2 ** 2 - m4, 0.0))
            cn0 = 10 * math.log10(max(signal / max(m2 - signal, 1e-30), 1e-30)) + 30
            out.append(Summary(peak.prn, peak.doppler, doppler, spread,
                               self.ms >= c.SETTLED + c.LOCK_WINDOW and spread < c.LOCKED, cn0,
                               math.sqrt(signal) / c.FRAME))
        return out

    def report(self, summaries):
        """Each satellite followed: its Doppler from acquisition and from
        tracking, its frequency's spread and whether that makes it locked,
        and its C/N0; then how long the tracking took."""
        print("    PRN   Doppler (Hz): acquired -> tracked   spread (Hz)   locked   C/N0 (dB-Hz)")
        for s in summaries:
            # Each number ends where its heading does.
            print(f"    G{s.prn:02d}   {s.acquired:+22.0f} -> {s.doppler:+7.1f}   {s.spread:11.1f}   "
                  f"{'yes' if s.locked else 'no':>6}   {s.cn0:12.1f}")
        print(f"tracked for {self.ms} ms; {sum(s.locked for s in summaries)} of {len(summaries)} locked")
