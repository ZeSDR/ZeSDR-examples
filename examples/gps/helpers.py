#
# helpers.py: GPS's building blocks: the C/A codes, the code at any phase, the carrier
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
# What the GPS example's steps all build on: a satellite's code, laid out
# at the receiver's samples, and a carrier at some frequency and phase.
# Step 1 searches with them, step 2 follows with them, steps 3 and 4
# rebuild with them. The samples themselves come from common/stream.py.

import numpy as np


# The codes. Each satellite's C/A code is a Gold code, made by two 10-stage
# shift registers, G1 and G2, both starting as all ones and clocked 1023
# times, the length after which a 10-stage register repeats (IS-GPS-200,
# section 3.3.2):
#
#     G1's feedback:  1 + x^3 + x^10
#     G2's feedback:  1 + x^2 + x^3 + x^6 + x^8 + x^9 + x^10
#
# Each chip is G1's last stage XOR two of G2's stages. Which two is the
# satellite's own choice (Table 3-Ia), and it picks a different delay of
# G2's sequence, so every satellite gets a different code. The codes are
# made so that one correlated with itself peaks sharply when lined up,
# and correlated with any other gives almost nothing: that is how 32
# satellites share one frequency.

G2_TAPS = {                             # G2's two stages per PRN, numbered 1 to 10 as in the standard.
    1: (2, 6),   2: (3, 7),   3: (4, 8),   4: (5, 9),   5: (1, 9),   6: (2, 10),
    7: (1, 8),   8: (2, 9),   9: (3, 10), 10: (2, 3),  11: (3, 4),  12: (5, 6),
    13: (6, 7), 14: (7, 8),  15: (8, 9),  16: (9, 10), 17: (1, 4),  18: (2, 5),
    19: (3, 6), 20: (4, 7),  21: (5, 8),  22: (6, 9),  23: (1, 3),  24: (4, 6),
    25: (5, 7), 26: (6, 8),  27: (7, 9),  28: (8, 10), 29: (1, 6),  30: (2, 7),
    31: (3, 8), 32: (4, 9),
}


def ca_chips(prn):
    """The 1023 chips of `prn`'s C/A code as +1 and -1 (int8). The loop is
    the standard's shift-register diagram, step by step."""
    a, b = G2_TAPS[prn]
    g1, g2 = [1] * 10, [1] * 10                     # Stages 1 to 10 at the indices 0 to 9.
    chips = np.empty(2 ** 10 - 1, np.int8)
    for i in range(len(chips)):
        chips[i] = g1[9] ^ g2[a - 1] ^ g2[b - 1]    # The output: G1's last stage, G2's two.
        g1 = [g1[2] ^ g1[9]] + g1[:9]               # Shifted on, the feedback into stage 1.
        g2 = [g2[1] ^ g2[2] ^ g2[5] ^ g2[7] ^ g2[8] ^ g2[9]] + g2[:9]
    return (1 - 2 * chips).astype(np.int8)          # Logic 0 is sent as +1, logic 1 as -1.


# The code at the receiver's samples. The radio takes 4.096 million samples
# a second; the code runs at 1.023 million chips a second, a little faster
# or slower with the satellite's motion. The samples are never resampled.
# The code is laid out at them instead: sample n gets the chip on the air
# at its instant,
#
#     chip = floor(code_phase + n * code_rate / rate)  mod 1023
#
# where code_phase is the chip (and its fraction) at sample 0. At the code's
# own rate, about 4.004 samples a chip: most chips get 4 samples, every
# 256th or so gets 5.

def code_at(chips, code_phase, code_rate, rate, count):
    """The ±1 `chips` at `count` samples of `rate`, from `code_phase`
    (chips) at sample 0 on, at `code_rate` chips a second: float32. One
    code, or a row each: `chips` (codes, 1023), the code phase and the
    code rate one for all or one a row."""
    n = np.arange(count)
    chip_at = np.floor(np.asarray(code_phase)[..., None] + np.multiply.outer(code_rate / rate, n))
    index = chip_at.astype(np.int64) % chips.shape[-1]
    return np.take_along_axis(chips, np.broadcast_to(index, chips.shape[:-1] + (count,)), axis=-1).astype(np.float32)


# The carrier. A signal at frequency f and phase theta is
# exp(j * (theta + 2*pi * f * t)): multiplying the samples by its
# conjugate moves f to 0 Hz and turns the phase back by theta.

def carrier(phase, frequency, rate, count):
    """exp(j * (`phase` + 2*pi * `frequency` * n / `rate`)) at `count`
    samples: complex64, the angle computed in float64 first. A row each
    for an array of frequencies, the phase one for all or one a row."""
    angle = np.asarray(phase)[..., None] + np.multiply.outer(2 * np.pi * frequency, np.arange(count)) / rate
    return np.exp(1j * angle).astype(np.complex64)


def levels(samples):
    """The samples' rms and their largest magnitude, shares of full scale."""
    return float(np.sqrt(np.mean(np.abs(samples) ** 2))), float(np.max(np.abs(samples)))
