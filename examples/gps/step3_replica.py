#
# step3_replica.py: the locked satellites made anew, from their FLL output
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
# How can we know what the tracking found is right? By making each locked
# satellite's signal anew from its FLL output alone, as the loops left it:
# its frequency and code rate, its carrier phase and code phase at the
# next frame's start, and its amplitude. Nothing else, no history:
#
#     satellite = amplitude  x  bit  x  carrier(phase, frequency)  x  code(code phase, code rate)
#
# for 40 ms from that frame on. The bit is 0, sent as +1, for 20 ms, then
# 1, sent as -1, for 20 ms: one GPS data bit of each value. The satellites
# add up into one 40 ms synthetic sky.
#
# Step 1 then searches it, and must find each satellite where its FLL output
# says it is: its code phase, turned into the sample step 1 reports
# (acquisition's sample k is a code phase of -k samples' worth of chips),
# within a sample, its frequency within a Doppler bin, and no other
# satellite at all. Where it is found is the proof, not how strongly: in a
# sky without noise, a weak satellite's search is limited by the stronger
# ones' codes leaking in, and over 40 ms its metric may stay below the
# threshold while its peak sits exactly where it should.

import numpy as np

import helpers


class Replica:
    """The locked satellites made anew from their FLL output."""

    def __init__(self, config):
        """The codes, the same as the tracking's."""
        self.config = config
        self.chips = {prn: helpers.ca_chips(prn) for prn in config.PRNS}

    def synthetic_sky(self, outputs):
        """40 ms of every satellite of `outputs` (step 2's FLL output), added
        together: bit 0 for 20 ms, bit 1 for 20 ms."""
        c = self.config
        phase, frequency = np.array([o.phase for o in outputs]), np.array([o.frequency for o in outputs])
        code_phase, code_rate = np.array([o.code_phase for o in outputs]), np.array([o.code_rate for o in outputs])
        amplitude = np.array([o.amplitude for o in outputs])
        chips = np.reshape([self.chips[o.prn] for o in outputs], (len(outputs), c.CODE_LENGTH))
        bits = np.repeat([1.0, -1.0], c.CHUNK // 2)                 # 0 is sent as +1, 1 as -1.
        rows = (amplitude[:, None] * helpers.carrier(phase, frequency, c.RATE, c.CHUNK)
                * helpers.code_at(chips, code_phase, code_rate, c.RATE, c.CHUNK))   # A satellite each.
        return (bits * rows.sum(axis=0)).astype(np.complex64)

    def compare(self, peaks, outputs):
        """Step 1's Peaks in the synthetic sky against the FLL `outputs`:
        each satellite found within a sample of its code phase and a bin of
        its frequency, and no other. Returns whether all agree."""
        c, frame = self.config, self.config.FRAME
        expected = {o.prn: o for o in outputs}
        print("    PRN   code phase (samples): FLL / step 1   Doppler (Hz): FLL / step 1   metric   same")
        same = True
        for p in peaks:
            if p.prn in expected:
                o = expected[p.prn]
                sample = round(-o.code_phase * c.RATE / c.CHIP_RATE) % frame
                distance = abs(sample - p.sample)
                agree = min(distance, frame - distance) <= 1 and abs(p.doppler - o.frequency) <= c.DOPPLER_STEP
                # Each number ends where its heading does.
                print(f"    G{p.prn:02d}   {sample:26d} / {p.sample:6d}   {o.frequency:+18.1f} / {p.doppler:+6.0f}   "
                      f"{p.metric:6.1f}   {'yes' if agree else 'NO'}")
            elif p.present:
                agree = False
                print(f"    G{p.prn:02d}   {'':26s} / {p.sample:6d}   {'':18s} / {p.doppler:+6.0f}   "
                      f"{p.metric:6.1f}   NO: not made anew")
            else:
                continue
            same &= agree
        print(f"step 1 {'finds' if same else 'does NOT find'} every satellite where its FLL output puts it"
              f"{', and no other' if same else ''}")
        return same
