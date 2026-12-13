#
# step1_acquisition.py: which GPS satellites are there, found by brute force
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
# Every GPS satellite sends on the same frequency, L1, and its signal
# arrives about 20 dB below the receiver's own noise: it cannot be seen in
# a spectrum at all. What makes it findable is its code (helpers.py).
# Multiplying the received samples by the same code, lined up, and adding
# them up over the millisecond turns the satellite's 4096 tiny samples into
# one large sum, while the noise, which does not follow the code, mostly
# cancels. That is correlation, and finding the satellites is a search for
# where it peaks:
#
#   - which code (PRN 1 to 32): one search for each satellite's code;
#   - where in its millisecond the code starts (the code phase): the
#     satellite is about 20 000 km away and moving, and the 1023 chips
#     arrive shifted by an unknown amount;
#   - at what frequency (the Doppler): the satellite moves towards or away
#     from us at up to about 900 m/s along the line of sight, which shifts
#     L1 by up to about +-5 kHz, and the board's oscillator adds an error of
#     its own.
#
# Acquisition tries them all, over 100 ms. The method is that of gnss-acq
# (bare-metal-gps), a teaching tool by the same author.

import threading
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import scipy.fft

import helpers

# A satellite's best match: its PRN, its Doppler in Hz and its row (the
# bin), its code phase in chips and in samples (where its code starts in
# the frame), the metric, its SNR in dB, whether it crosses the threshold,
# and its amplitude (full scale 1).
Peak = namedtuple("Peak", "prn doppler bin code_phase sample metric snr_db present amplitude")


class Acquisition:
    """The search of every code over every Doppler bin and code phase."""

    def __init__(self, config):
        """What never changes, made once: every code's spectrum and every
        Doppler bin's waveform."""
        self.config = config
        self.doppler = np.arange(config.DOPPLER_MIN, config.DOPPLER_MAX + config.DOPPLER_STEP / 2,
                                 config.DOPPLER_STEP)
        self.code_spectra = self.code_spectra_of(config)
        self.waveforms = self.waveforms_of(config, self.doppler)

    # The sky, frame by frame. The step listens to the stream with a hook,
    # which only collects: it must return within a frame's time. Once it has
    # FRAMES frames it lets go of the stream, and the search runs here, in
    # the program's own thread, while the stream goes on receiving.

    def run(self, sky):
        """FRAMES frames from the stream `sky`, searched: (every PRN's Peak,
        the counter of the first frame searched, the samples searched)."""
        frames, done = [], threading.Event()

        def hook(counter, samples):
            frames.append((counter, samples))
            if len(frames) == self.config.FRAMES:
                done.set()

        sky.subscribe(hook)
        try:
            sky.wait(done)
        finally:
            sky.unsubscribe(hook)
        samples = np.concatenate([x for _, x in frames[:self.config.FRAMES]])
        return self.search(samples), frames[0][0], samples

    # The correlation, all code phases at once. Lined up at a shift of k
    # samples, the code's correlation with a frame x is
    #
    #     corr[k] = sum over n of x[n] * c[n - k]        (n - k taken modulo FRAME)
    #
    # For every k that is FRAME * FRAME = 16.8 million multiplications. The
    # code repeats, so the shift is circular, and the correlation theorem
    # gives all FRAME of them at once, from three FFTs:
    #
    #     corr = IFFT( FFT(x) * conj(FFT(c)) )
    #
    # conj(FFT(c)) never changes: each code's, laid out at one frame of
    # samples, is computed once.

    @staticmethod
    def code_spectra_of(config):
        """conj(FFT(code)) of every PRN at one frame of samples: (32,
        FRAME) complex64, PRN 1 first."""
        codes = np.stack([helpers.code_at(helpers.ca_chips(prn), 0, config.CHIP_RATE, config.RATE, config.FRAME)
                          for prn in config.PRNS])
        return np.conj(scipy.fft.fft(codes, axis=-1)).astype(np.complex64)

    # The Doppler. The correlation only adds up when the satellite sits at
    # (almost exactly) 0 Hz: a frequency error f turns its phase by f * 1 ms
    # turns over the code period, and at 500 Hz, half a turn, the sum cancels
    # itself. So every frequency is tried: the samples are multiplied by
    # exp(-j * 2*pi * f * t), the carrier's conjugate, which moves a signal
    # at f to 0 Hz, for f from DOPPLER_MIN to DOPPLER_MAX in DOPPLER_STEP
    # steps: 57 bins.
    #
    # How fine the steps must be: a 1 ms correlation falls off as
    # sinc(f * 1 ms), about +-1 kHz wide. 250 Hz steps put every satellite
    # within 125 Hz of a bin, which costs it at most 5 % of its peak power
    # (0.2 dB). Finer steps are not needed: tracking (step 2) finds the
    # frequency to a fraction of a Hz, and its frequency loop pulls in from
    # up to 250 Hz off, twice the worst start that 250 Hz steps leave it.
    #
    # The waveforms are one code period long and start again at t = 0 for
    # every frame. That restarts the oscillator's phase every millisecond,
    # which does no harm: only the power |corr|^2 is kept, and it does not
    # depend on the phase. (Tracking, step 2, keeps the phase.)

    @staticmethod
    def waveforms_of(config, doppler):
        """exp(-j * 2*pi * f * t) over one frame for each of the `doppler`
        bins: (bins, FRAME) complex64."""
        return np.conj(np.stack([helpers.carrier(0, f, config.RATE, config.FRAME) for f in doppler]))

    # The search. First every 1 ms frame is mixed down to every Doppler bin
    # and transformed, once: that does not depend on the satellite, so all 32
    # share it. Then each satellite's code spectrum multiplies those spectra,
    # and the inverse FFT gives its correlation at every code phase of every
    # Doppler bin. The power |corr|^2 of the 100 frames is added up: a
    # satellite's peak sits at the same place in every frame and grows with
    # each, while the noise only grows as its average. Adding powers, not the
    # complex sums, is deliberate: the satellite's data bits flip its sign
    # every 20 ms, and complex sums across a flip would cancel.
    #
    # Speed. The search is 32 codes x 100 frames x 57 bins: 182 400 inverse
    # FFTs of 4096 points. The Doppler bins do not depend on one another, so
    # they are cut into groups of DOPPLER_GROUP, each searched in a thread of
    # its own (NumPy and SciPy let go of Python's lock while they compute).
    # A group's 12 rows of a frame's spectrum, 384 KB, stay in its core's
    # cache while all 32 codes use them, and the FFT works in place in one
    # buffer, so no memory is fetched anew for each. Measured on a 10-core
    # i9-10900K: 2.2 s; threads over the frames took about three times as
    # long.

    def search(self, samples):
        """Every PRN's Peak in `samples` (whole frames of them), PRN 1
        first."""
        spectra = self.spectra_of(samples)
        groups = [slice(first, first + self.config.DOPPLER_GROUP)
                  for first in range(0, len(self.doppler), self.config.DOPPLER_GROUP)]
        with ThreadPoolExecutor() as pool:
            parts = pool.map(lambda bins: self.correlate(spectra[:, bins], self.code_spectra), groups)
            power = np.concatenate(list(parts), axis=1)
        frames = len(samples) // self.config.FRAME
        return [self.find_peak(prn, p, frames) for prn, p in zip(self.config.PRNS, power)]

    def spectra_of(self, samples):
        """The frames of `samples`, each mixed to every Doppler bin, as
        spectra: (frames, bins, FRAME) complex64."""
        frames = samples.reshape(-1, 1, self.config.FRAME)          # (frames, 1, FRAME)
        return scipy.fft.fft(frames * self.waveforms, axis=-1, workers=-1)

    @staticmethod
    def correlate(spectra, code_spectra):
        """Every code's power, |corr|^2 added over the frames of `spectra`
        (frames, bins, FRAME), for each of the `code_spectra`: (codes,
        bins, FRAME) float32, a row per Doppler bin, a column per code
        phase."""
        power = np.zeros((len(code_spectra),) + spectra.shape[1:], np.float32)
        corr = np.empty(spectra.shape[1:], np.complex64)           # One buffer, used again and again.
        for spectrum in spectra:                                    # One 1 ms frame.
            for code_spectrum, sum_ in zip(code_spectra, power):
                np.multiply(spectrum, code_spectrum, out=corr)      # FFT(x) * conj(FFT(c)) ...
                scipy.fft.ifft(corr, axis=-1, overwrite_x=True)     # ... and back, in place: corr.
                # |corr|^2 = real^2 + imag^2: a complex64 array is pairs of
                # float32, squared in place, without a temporary array.
                parts = corr.view(np.float32).reshape(*corr.shape, 2)
                np.square(parts, out=parts)
                sum_ += parts[..., 0]
                sum_ += parts[..., 1]
        return power

    # The decision. A satellite gives one sharp peak, about two chips wide (a
    # chip's correlation falls to nothing one chip either side); noise gives
    # a landscape of small, equal hills. So the peak is compared with the
    # highest hill in its own Doppler row, the peak's own +-1 chip left out:
    # about 1 for noise, clearly more for a satellite. THRESHOLD, 2.5, is
    # gnss-acq's. The SNR, the peak over the average of the whole search,
    # tells how strong the satellite is.
    #
    # The peak also tells the satellite's amplitude A. In one frame its
    # correlation is A * FRAME, so its power, added over the frames, is
    # frames * (A * FRAME)^2, on top of the noise's own power there: about
    # the average of the whole search.

    def find_peak(self, prn, power, frames):
        """`prn`'s Peak in its `power` (bins, FRAME), added over `frames`."""
        config = self.config
        row, k = np.unravel_index(np.argmax(power), power.shape)
        distance = np.abs(np.arange(config.FRAME) - k)
        distance = np.minimum(distance, config.FRAME - distance)    # Circular: the code repeats.
        others = power[row][distance > config.RATE / config.CHIP_RATE]   # More than one chip away.
        metric = float(power[row, k] / others.max())
        snr_db = float(10 * np.log10(power[row, k] / power.mean()))
        amplitude = float(np.sqrt(max(power[row, k] - power.mean(), 0) / (frames * config.FRAME ** 2)))
        return Peak(prn, float(self.doppler[row]), int(row), k / config.RATE * config.CHIP_RATE, int(k), metric,
                    snr_db, metric >= config.THRESHOLD, amplitude)

    def report(self, peaks):
        """The satellites found, in PRN order as steps 2 and 3 list them, as
        a table; then the others' best metric, to show how far below the
        threshold noise stays."""
        found = [p for p in peaks if p.present]                     # The Peaks come in PRN order.
        print(f"{len(found)} of {len(peaks)} satellites cross the threshold ({self.config.THRESHOLD:g}):")
        print("    PRN   Doppler (Hz)   code phase (chips)   metric   SNR (dB)")
        for p in found:
            print(f"    G{p.prn:02d}   {p.doppler:+12.0f}   {p.code_phase:18.1f}   {p.metric:6.1f}   {p.snr_db:8.1f}")
        rest = [p for p in peaks if not p.present]
        if rest:
            best = max(rest, key=lambda p: p.metric)
            print(f"the others: metric {best.metric:.2f} at most (G{best.prn:02d})")
