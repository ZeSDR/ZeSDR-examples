#
# step0_loop_delay.py: the delay from TX1 to RX2, by a sinc pulse sent and heard back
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
# Step 4 sends the synthetic sky on TX1 for a counter; RX2 hears it back a
# little later: the board's transmit pipeline, the cable and the attenuator,
# and RX2's receive pipeline lie between. Step 0 measures that delay first,
# so that step 4 can send the sky that much early.
#
# The pulse: a sinc across one whole frame, its zeros LOOP_SPACING samples
# apart (about FRAME / 2 / LOOP_SPACING oscillations either side of its
# peak, a band RATE / LOOP_SPACING wide), under a Blackman window that
# brings it to nothing at the frame's edges. A sinc is a band-limited
# impulse: its correlation is itself, one clear peak, and its spectrum is
# flat across its band, where the delay turns into a phase that grows
# straight with frequency.
#
# One sideband: the pulse is mixed up by LOOP_SHIFT, more than half its
# band, so that all of it lies above DC. The board's DC offset and its
# LO's leak sit at DC, where the pulse has nothing; and the image that the
# I/Q imbalance makes of it falls below DC, mirrored, where the pulse has
# nothing either. Two sidebands would each lie under the other's image,
# which would pull the phase, and the delay with it.
#
# LOOP_PULSES pulses go out on TX1 in one go, one every other frame from a
# frame's counter on, so that the frame after each holds what the delay
# carries over. The first plays LOOP_LEAD ms after the latest frame heard:
# time to make all their packets and send them ahead of their counters, so
# that none plays late, cut short. RX2's two frames of each are kept, and
# in each of LOOP_BATCHES batches of them, added together (the pulses
# alike, the noise not):
#
#   1. Whole samples: the peak of the sum's correlation with the pulse.
#   2. The fraction: with the whole samples taken off, the phase of the
#      cross-spectrum, the sum's spectrum times the pulse's conjugate, is
#      a straight line over the pulse's band, a + 2*pi*f*(-fraction): its
#      slope, fitted, gives the fraction. a, the carrier's phase from TX1
#      to RX2, does not matter.
#
# The delay is the batches' truncated mean: sorted, LOOP_TRIM of them cut
# off at either end and the middle averaged, so that a stray batch (a burst
# of interference, a pulse cut short) does not pull it. Its error is the
# truncated mean's: the spread of the batches winsorized (the cut ones set
# to the nearest kept), over the share kept times the root of their number.
#
# No clear peak (less than LOOP_CLEAR times the correlation's rms) in the
# sum of all, or in fewer than half of the batches: no pulse heard clearly
# enough for a delay, and run.py stops there.

import threading
from collections import namedtuple

import numpy as np
import scipy.fft

import helpers

# The loop's delay: in samples and its standard error, the pulses heard
# and the correlation's peak over its rms (how clear the pulse was).
Delay = namedtuple("Delay", "samples error pulses clarity")


class LoopDelay:
    """The delay from TX1 to RX2, by sinc pulses sent and heard back."""

    def __init__(self, config):
        """The pulse, made once: complex64, its peak at LOOP_LEVEL, mixed
        up by LOOP_SHIFT."""
        self.config = config
        offsets = np.arange(config.FRAME) - config.FRAME / 2    # From the middle.
        shape = config.LOOP_LEVEL * np.sinc(offsets / config.LOOP_SPACING) * np.blackman(config.FRAME)
        self.pulse = (shape * helpers.carrier(0, config.LOOP_SHIFT, config.RATE, config.FRAME)).astype(np.complex64)

    def run(self, sky):
        """LOOP_PULSES pulses sent on the stream `sky`'s TX1, the first
        LOOP_LEAD ms after the latest frame, and RX2's frames of them
        collected by a hook: their Delay, or None when RX2 heard no pulse."""
        c, n = self.config, self.config.FRAME
        count = 2 * c.LOOP_PULSES                               # Frames: a pulse, then its tail.
        block = np.zeros((c.LOOP_PULSES, 2, n), np.complex64)
        block[:, 0] = self.pulse
        frames, latest, start = {}, None, None                  # start: the first pulse's, once known.
        heard, done = threading.Event(), threading.Event()

        def hook(counter, samples):
            nonlocal latest
            latest = counter                                    # The newest frame's counter.
            heard.set()
            if start is not None and start <= counter < start + count * n:
                frames[counter] = samples                       # Read-only, the stream's own: kept as it is.
                if len(frames) == count:
                    done.set()

        sky.subscribe(hook, 2)
        try:
            sky.wait(heard)
            start = latest + n + c.LOOP_LEAD * n
            sky.transmit(block.reshape(-1), start)
            sky.wait(done)
        finally:
            sky.unsubscribe(hook)
        received = np.stack([frames[start + k * n] for k in range(count)]).reshape(c.LOOP_PULSES, 2 * n)
        return self.estimate(received)

    def estimate(self, received):
        """The Delay from RX2's two frames of each pulse, (pulses, 2 *
        FRAME): the truncated mean of LOOP_BATCHES batches' delays and its
        error; None when the sum of all, or fewer than half of the
        batches, hold a clear pulse."""
        c = self.config
        whole, clarity = self.delay_of(received.sum(axis=0))
        if whole is None:
            return None
        delays = [self.delay_of(part.sum(axis=0))[0] for part in np.array_split(received, c.LOOP_BATCHES)]
        delays = np.sort([d for d in delays if d is not None])
        if 2 * len(delays) < c.LOOP_BATCHES:
            return None

        # The middle kept, LOOP_TRIM cut off either end; the cut ones set to
        # the nearest kept (winsorized) for the spread.
        cut = int(c.LOOP_TRIM * len(delays))
        kept = delays[cut:len(delays) - cut]
        winsorized = np.clip(delays, kept[0], kept[-1])
        error = float(winsorized.std(ddof=1) / (len(kept) / len(delays) * np.sqrt(len(delays))))
        return Delay(float(kept.mean()), error, len(received), clarity)

    def delay_of(self, x):
        """The delay of the pulse in `x` (two frames from the pulse's
        counter on), in samples, and how clear its correlation's peak is:
        (None, clarity) when no peak stands out."""
        n = len(x)
        template = np.conj(scipy.fft.fft(self.pulse, n))        # The pulse padded to x's length.
        products = template * scipy.fft.fft(x)
        correlation = np.abs(scipy.fft.ifft(products))
        peak = int(np.argmax(correlation))
        clarity = float(correlation[peak] / np.sqrt(np.mean(correlation ** 2)))
        if clarity < self.config.LOOP_CLEAR:
            return None, clarity
        whole = peak if peak < n // 2 else peak - n             # The correlation is circular.

        # The fraction: the cross-spectrum's phase, the whole samples taken
        # off, fitted as a line over the pulse's band (above DC, all of it),
        # whose bins alone are worked on.
        power = np.abs(template) ** 2
        band = power > self.config.LOOP_BAND * power.max()
        f = scipy.fft.fftfreq(n)[band]                          # Cycles a sample.
        rest = products[band] * np.exp(2j * np.pi * f * whole)
        # Turned back by their sum's phase first, the phases lie near 0: no
        # unwrapping, no turn lost at the band's noisy edges. Each bin
        # weighed by its magnitude, as its phase's noise goes with 1 over it
        # (the sum's own magnitude scales all alike, which the fit ignores).
        z = rest * np.conj(rest.sum())
        slope = np.polyfit(2 * np.pi * f, np.angle(z), 1, w=np.abs(z))[0]
        return whole - slope, clarity

    def report(self, delay):
        """One line: the delay in samples and ns, its error, the pulses."""
        c = self.config
        if delay is None:
            print(f"no pulse heard clearly on RX2: no correlation's peak {c.LOOP_CLEAR:g} times its rms, "
                  f"in the sum of all pulses or in half the batches of them")
            return
        print(f"TX1 -> RX2: {delay.samples:.3f} samples ({1e9 * delay.samples / c.RATE:.0f} ns), "
              f"+- {delay.error:.3f}, from {delay.pulses} pulses (the peak {delay.clarity:.0f} times the rms)")
