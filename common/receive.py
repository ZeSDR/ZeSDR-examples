#
# receive.py: both receivers' samples on this computer, with their counters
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
#     with Receiver(radio, checks=False) as rx:
#         radio.tone(1, 6)                      # the chip's own tone
#         peaks = rx.peaks()                    # the largest magnitude on each channel
#
#     with Downmixed(radio, offset=480e3, decimation=32) as dmx:
#         for counter, samples in dmx.packets():
#             ...                               # samples: (frames, 2)
#
# Receiver, entered, switches the transmitters on (the chip's tone goes out
# through them, the stream itself sends nothing; with transmit=False they
# stay off, for a program that only listens) and has the board send the
# receivers' samples to this computer, in packets of `sets` sample sets;
# left, it switches both off again. peaks() takes a short look at them, for
# the levels (levels.py); stream.py's Stream reads the packets itself.
#
# Downmixed has two of the board's downmixers do the mixing and filtering,
# so that only two narrow streams cross the network.

import time

import numpy as np

from bitqan.downmix.packets import HEADER_SIZE as DOWNMIX_HEADER_SIZE, SAMPLE_SIZE as DOWNMIX_SAMPLE_SIZE
from zesdr_client.downmix import Downmix
from zesdr_client.iq import IQ
from bitqan.iqstream.packets import channel_count

RECEIVE_BOTH = 3                        # The channel mask of RX1 and RX2.
RECEIVE_PEAK_SETS = 50_000              # Sample sets read to find the peaks.


class Receiver:
    """The receivers of `radio` (mask RECEIVE_BOTH, or 1 for RX1) streamed
    to this computer in packets of `sets`, as a context manager."""

    def __init__(self, radio, sets=None, mask=RECEIVE_BOTH, checks=True, transmit=True):
        """Takes the radio (holding the lease), the packet size (None: as
        many sets as the SDR's MTU lets a packet hold), the channels,
        whether the network checks run and say what to mend (not worth it
        for a short read that does not mind a lost packet), and whether
        the transmitters are switched on while it receives."""
        self.iq, self.sets, self.mask = IQ(radio, checks=checks), sets, mask
        self.channels, self.rate = channel_count(mask), None
        self.transmit = transmit

    def __enter__(self):
        """Slot 1 to this computer (the network checks run and say what to
        mend), the transmitters on unless told not to, the receivers
        streaming."""
        self.iq.__enter__()
        try:
            self.rate = self.iq.radio.rx.rate
            self.sets = self.sets or self.iq.max_sets(self.mask)
            if self.transmit:
                self.iq.stream_tx(True)
            self.iq.stream_rx(self.mask, self.sets)
        except BaseException as e:
            self.iq.__exit__(type(e), e, e.__traceback__)
            raise
        return self

    def __exit__(self, *exc):
        """Receiving and transmitting off, slot 1 off."""
        return self.iq.__exit__(*exc)

    def peaks(self):
        """The largest magnitude on each channel, a share of full scale,
        from samples that arrived after this call began."""
        self.iq.drain()
        got = self.iq.collect(sets=RECEIVE_PEAK_SETS)
        samples = np.concatenate([x for _, _, x in got])
        return np.atleast_1d(np.max(np.abs(samples), axis=0)).astype(float)


class Downmixed:
    """Two of the gateware's downmixers, on RX1 and RX2, each moving the
    band around `offset` Hz from the receive LO to 0 Hz and decimating it
    by `decimation`, as a context manager: the board does the mixing and
    the filtering, and only the two narrow streams cross the network.
    Entered, it also switches the chip's transmit and receive on (the
    chip's own tone goes out through the transmitters). `gaps` counts the
    places where packets did not arrive, from jumps of their counters;
    figures() tells the throughput, the sample rates and the data so far."""

    def __init__(self, radio, offset, decimation):
        """Takes the radio (holding the lease), the band's centre and the
        decimation (4, 8, 16 or 32)."""
        self.radio, self.offset, self.decimation = radio, offset, decimation
        self.dmx, self.gaps = Downmix(radio), 0
        self.bytes = self.samples = 0                   # Received so far: UDP payload, per receiver.
        self.then, self.rate = (time.monotonic(), 0, 0), None

    def __enter__(self):
        """Both downmixers set, transmit and receive on."""
        self.dmx.__enter__()
        try:
            for n, channel in enumerate(("rx1", "rx2")):
                self.dmx.set(n, channel, self.offset, self.decimation)
            self.rate = self.radio.rx.rate
            self.radio.enable("both")
            self.then = (time.monotonic(), 0, 0)
        except BaseException as e:
            self.dmx.__exit__(type(e), e, e.__traceback__)
            raise
        return self

    def __exit__(self, *exc):
        """The downmixers off, then their slot."""
        return self.dmx.__exit__(*exc)

    def packets(self):
        """(counter, samples) of each packet as it comes: the instant of its
        first sample, and the two streams as (frames, 2), complex at full
        scale 1.0, sample k at counter + k * decimation."""
        expected = None
        for frames in self.dmx:
            samples = np.stack([frames.streams[0], frames.streams[1]], axis=1)
            if expected is not None and frames.counter != expected:
                self.gaps += 1
            expected = frames.counter + len(samples) * self.decimation
            self.bytes += DOWNMIX_HEADER_SIZE + samples.size * DOWNMIX_SAMPLE_SIZE
            self.samples += len(samples)
            yield frames.counter, samples

    def figures(self):
        """One line: the throughput since the last call (UDP payload, in
        Mbit/s), the chip's sample rate, the downmixed rate measured on
        each receiver, and the data received so far, in GB."""
        now = time.monotonic()
        then, bytes_then, samples_then = self.then
        seconds = max(now - then, 1e-9)
        self.then = (now, self.bytes, self.samples)
        return (f"{(self.bytes - bytes_then) * 8 / seconds / 1e6:.2f} Mbit/s    "
                f"{self.rate / 1e6:g} MS/s at the chip, {(self.samples - samples_then) / seconds / 1e3:.1f} kS/s "
                f"downmixed on each receiver    {self.bytes / 1e9:.3f} GB received")
