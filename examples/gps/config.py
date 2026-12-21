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

# The radio: RX1 at L1; with --transmit, RX1 and RX2, and TX1 (2R2T).
RATE = 4.096e6                          # Samples a second: 4096 in each 1 ms code period.
GAIN = 40                               # dB: RX1's gain, set by hand (no automatic gain control), as
                                        # ZeSDR's GNSS settings have it.
GAIN_RX2 = 40                           # dB: RX2's, with --transmit, likewise: TX1 heard by cable
                                        # through the bench's attenuator; 0 to 70 dB.
MTU = 1500                              # Bytes in a network packet: Ethernet's normal frames.
SETS = 128                              # Sample sets in one packet, each way: a 32nd of a code period.
FRAME = 4096                            # Samples in one code period at RATE: the frame each hook gets.
CLIPPED = 0.98                          # A sample this close to full scale was clipped.

# Step 0, the loop's delay from TX1 to RX2, with --transmit: sinc pulses.
LOOP_SPACING = 16                       # Samples between the sinc's zeros: 128 oscillations either side, 256 kHz wide.
LOOP_SHIFT = RATE / LOOP_SPACING        # Hz the pulse is mixed up by, its band's width: the band from half a
                                        # width to one and a half above DC, 128 to 384 kHz.
LOOP_LEVEL = 0.5                        # The pulse's peak, a share of full scale.
LOOP_PULSES = 100                       # Pulses sent, one every other frame: 200 ms.
LOOP_LEAD = 300                         # Milliseconds from the latest frame to the first pulse: their packets
                                        # made and sent ahead of them.
LOOP_BATCHES = 20                       # Batches of them, a delay each ...
LOOP_TRIM = 0.25                        # ... sorted, this share cut off either end, the middle half averaged.
LOOP_BAND = 0.1                         # The band fitted: where the pulse's power is this share of its peak.
LOOP_CLEAR = 8.0                        # A correlation's peak this many times its rms: a pulse heard.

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
CHUNK = 2 * BIT * FRAME                 # Samples in those 40 ms; step 4 sends as many at a time.

# Step 4, transmission: the signal of step 3, chunk after chunk, on TX1,
# while RX1 and RX2 are captured.
TX_MARGIN = 20                          # Milliseconds a chunk is sent ahead of its start, at least.
TX_GAIN = -89.75                        # dB: TX1's gain, its lowest, for a 10 dB attenuator (-86.75 for
                                        # 13 dB). Above -40 dB only with --force: at 0 dB on a
                                        # PlutoSky R2, TX1 leaked into RX1 above RX1's own noise, far above
                                        # the real sky, so likely out into the room too.
TX_SCALE = 49                           # TX1's samples: each satellite at its amplitude on RX1, times this.
                                        # 12 satellites peak at about half of full scale; a chunk beyond
                                        # it stops the run. Step 5 says how strong RX2 hears them against
                                        # RX1: GAIN_RX2 or TX_SCALE x dB lower brings that x dB down.
TX_BEFORE = 100                         # Milliseconds captured before the first chunk ...
TX_AFTER = 100                          # ... and after the last: RX2 without the synthetic sky.

RECORD_EXTRA = 20                       # Seconds of RX1 and RX2 kept in memory beyond --transmit's: steps 0
                                        # to 3 and the margins; 32 MB a second.

# Step 5, comparison: the capture, offline.
SECOND = 1000                           # Frames compared together: 1 s.
