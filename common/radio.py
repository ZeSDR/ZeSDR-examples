#
# radio.py: the board, its lease and the chip set up for one channel each way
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
# One call does what every example needs before its first sample:
#
#     with open_radio("zesdr-XXXX.local", 1.5e9, 30.72e6) as radio:
#         ...
#
# It connects to the board's radio server (logged in with your SSH key, as
# zesdr_client does), takes the radio's lease (another program that holds
# it makes this one wait its turn), sets the chip up with one receiver and
# one transmitter, RX1 and TX1 (1R1T; with both=True, both pairs, 2R2T),
# tunes them to `frequency`, sets the sample rates and RF bandwidths, and
# starts the transmitters at their safe gain (levels.py). Leaving the block undoes what it changed and gives
# the lease back, also after Ctrl-C.
#
# Jumbo frames: a network packet carries at most its MTU's bytes, 1500
# after every reset of the board. At 9000 one packet holds six times the
# samples, so there are six times fewer packets to send, receive and
# check, which is what lets Python keep pace at a gigabit. The board has
# two limits for the samples' packets: `sdr`, what it sends, and `rx`,
# what it takes from the wire. Both are raised for the block and put back
# as they were at its end (they would otherwise hold until the board's
# next reset). This computer's interface must take jumbo frames too: the
# client's network checks say so, with the command that does it, when it
# does not.
#
# The receiver's I/Q correction. The AD936x corrects the small gain and
# phase difference between its I and Q paths, and by default keeps
# re-estimating that correction from the signal it receives (quadrature
# tracking). A single steady tone, which the examples send, is a poor
# input for the estimate: measured on a PlutoSky R2 with a 237 kHz tone,
# the loop hunted, ramping I's gain by +-4 % and snapping back every few
# milliseconds, while Q stayed within 0.3 %. So for the block the
# tracking is frozen: the chip keeps the correction it has and stops
# adjusting it. The radio server offers no request for this, so it is
# done through its register request, on the bits that ADI's driver names
# ENABLE_TRACKING_MODE_CH1 and _CH2 in REG_CALIBRATION_CONFIG_1, and the
# register is put back as it was.

from contextlib import contextmanager

from zesdr_client import Board
from zesdr_client.radio import Radio
from zesdr_client.transport import Names

from .levels import TX_GAIN_MAX

RADIO_BANDWIDTH_SHARE = 0.6             # The RF bandwidth, as a share of the sample rate.
RADIO_CHANNEL = 1                       # RX1 and TX1.
RADIO_MTU_JUMBO = 9000                  # Bytes of the largest packet the board's port carries.
# The board's packet limits a stream of samples needs, by the request's
# names: what the board sends (sdr) and what it takes from the wire (rx).
RADIO_MTU_LIMITS = {"MTU_LIMIT_SDR": "sdr_mtu", "MTU_LIMIT_RX": "rx_mtu"}
# How the client's messages name the board's address to the user: the
# examples' option, not the library's keyword.
RADIO_NAMES = Names(address="--board", source="--board")
RADIO_REG_CALIBRATION_CONFIG_1 = 0x169  # The AD936x's register of its I/Q correction.
RADIO_QUADRATURE_TRACKING = 0x03        # Its bits: tracking on RX1 and RX2.


@contextmanager
def open_radio(address, frequency, rate, mtu=RADIO_MTU_JUMBO, both=False):
    """The board at `address` (None: the board this runs on), its lease
    held, the chip in 1R1T on RX1 and TX1 (with `both`, in 2R2T on both
    pairs), tuned to `frequency` Hz at `rate` samples a second, the
    transmitter at TX_GAIN_MAX, the board's packets up to `mtu` bytes, the
    receiver's I/Q correction held still. Yields the zesdr_client Radio."""
    with Board.connect(address, names=RADIO_NAMES) as board, Radio(board) as radio:
        if both:
            radio.init("2r2t")
        else:
            radio.init("1r1t", rx=RADIO_CHANNEL, tx=RADIO_CHANNEL)
        radio.rx.rate = radio.tx.rate = round(rate)
        radio.rx.bandwidth = radio.tx.bandwidth = round(RADIO_BANDWIDTH_SHARE * rate)
        radio.rx.lo = radio.tx.lo = round(frequency)
        radio.tx.gain = TX_GAIN_MAX
        with packet_limits(radio, mtu), quadrature_tracking_frozen(radio):
            yield radio


@contextmanager
def packet_limits(radio, mtu):
    """The board's packet limits for samples (RADIO_MTU_LIMITS) at `mtu`
    bytes for the block, then put back as they were. On the board itself
    the samples never reach the wire, and nothing is changed."""
    if radio.board.peer is None:
        yield
        return

    # What the limits are now, and those that have to change.
    now = radio.request("net_get")
    changed = []
    try:
        for limit, field in RADIO_MTU_LIMITS.items():
            before = getattr(now, field)
            if before != mtu:
                radio.request("net_mtu", limit=limit, bytes=mtu)
                changed.append((limit, before))
        yield
    finally:
        # Put back, the last changed first.
        for limit, before in reversed(changed):
            radio.request("net_mtu", limit=limit, bytes=before)


@contextmanager
def quadrature_tracking_frozen(radio):
    """The AD936x's receive quadrature tracking off for the block, the
    correction it has kept; the register put back as it was."""
    before = radio.request("reg_read", address=RADIO_REG_CALIBRATION_CONFIG_1, count=1).values[0]
    radio.request("reg_write", address=RADIO_REG_CALIBRATION_CONFIG_1, value=before & ~RADIO_QUADRATURE_TRACKING)
    try:
        yield
    finally:
        radio.request("reg_write", address=RADIO_REG_CALIBRATION_CONFIG_1, value=before)
