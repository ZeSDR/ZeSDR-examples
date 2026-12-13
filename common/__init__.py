#
# __init__.py: the examples' shared helpers, the radio's mechanics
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
# Every example is written to teach signal processing, and reads from top
# to bottom as its lesson. What it needs of the radio, and what is not the
# lesson (the board's login and lease, the network's packets and their
# pacing, the levels, the live line), is here, behind a few plainly named
# calls:
#
#     radio.py     open_radio(): the board, its lease, the chip set up
#     receive.py   Receiver: the receivers' samples, a short look at them
#                  for the levels; Downmixed: the board's downmixers'
#                  narrow streams
#     stream.py    Stream: RX1 (or RX1 and RX2) as it comes, frame by
#                  frame, to the hooks subscribed; recorded to a .cs16 file
#                  and replayed; samples sent on TX1 to play from a given
#                  counter. Memory and Recording: frames kept, and written
#     levels.py    level_received(): the receive gains set so each
#                  receiver sees 80 % of full scale, the transmitters kept
#                  safe for the receivers
#     chart.py     phase_chart(), LiveChart: a phase drawn over time, into
#                  a file or live in a window
#     run.py       run(): an example's main(), the errors a user can mend
#                  shown in one line, Ctrl-C ended quietly
#
# Each is documented for the reader who wants to look under the hood.
