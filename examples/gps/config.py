#
# config.py: every number of the GPS example, in one place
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
# run.py hands this module to each step, and each step reads the numbers
# it needs. GPS's own numbers come first (IS-GPS-200 fixes them), then the
# radio's, then each step's settings.

# GPS, as IS-GPS-200 defines it.
L1 = 1575.42e6                          # Hz: the frequency every GPS satellite sends on.
CHIP_RATE = 1.023e6                     # Chips a second of the C/A code.
CODE_LENGTH = 1023                      # Chips in one code period: 1 ms.
PRNS = range(1, 33)                     # The satellites' codes, PRN 1 to 32.
BIT = 20                                # Milliseconds a data bit lasts: 20 code periods.

# The radio: RX1 at L1, nothing transmitted.
RATE = 4.096e6                          # Samples a second: 4096 in each 1 ms code period.
GAIN = 40                               # dB: the receiver's gain, as ZeSDR's GNSS settings have it.
MTU = 1500                              # Bytes in a network packet: Ethernet's normal frames.
SETS = 256                              # Samples in one packet: a 16th of a code period.
FRAME = 4096                            # Samples in one code period at RATE: the frame each hook gets.
CLIPPED = 0.98                          # A sample this close to full scale was clipped.

# Step 1, acquisition.
FRAMES = 100                            # Frames searched at once: 100 ms.
DOPPLER_MIN, DOPPLER_MAX = -7000, 7000  # Hz: the frequencies searched ...
DOPPLER_STEP = 250                      # ... in steps of this many Hz: tracking refines it.
THRESHOLD = 2.5                         # A peak this many times the next highest: a satellite.
DOPPLER_GROUP = 12                      # Doppler bins searched together, in one thread.

# Step 2, tracking, with the loops of gnss-acq (bare-metal-gps).
FLL_GAIN = 0.06                         # The frequency loop's step: 4 x 15 Hz x 1 ms, a 15 Hz loop.
DLL_GAIN = 0.008                        # The code loop's step: 4 x 2 Hz x 1 ms.
SETTLED = 200                           # Milliseconds the loops take to settle before a lock counts.
LOCK_WINDOW = 300                       # Milliseconds a lock, the Doppler and C/N0 are judged over.
LOCKED = 10.0                           # Hz: locked while the frequency's median distance from its median is less.
LOCK_LIMIT = 3000                       # Milliseconds of tracking at most, if not all lock before.

# Step 3, re-creation: 40 ms, a data bit 0 and a data bit 1 (BIT ms each),
# made anew from the FLL output and searched by step 1.
