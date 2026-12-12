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
# pacing, the levels, the WAV file's header, the live line), is here,
# behind a few plainly named calls:
#
#     radio.py     open_radio(): the board, its lease, the chip set up
#     duplex.py    DuplexStream: one packet played back to back, the
#                  samples received at the same instants returned
#     receive.py   Receiver: the receivers' samples alone, with their
#                  sample counters
#     levels.py    level(), level_received(): the gains set so each
#                  receiver sees 80 % of full scale, the transmitters kept
#                  safe for the receivers
#     chart.py     phase_chart(): a recorded phase drawn over time
#     wavfile.py   MonoWav: a 16-bit mono WAV file, finished on close
#     status.py    Status: one live line of figures on the terminal
#     run.py       run(): an example's main(), the errors a user can mend
#                  shown in one line, Ctrl-C ended quietly
#
# Each is documented for the reader who wants to look under the hood.
