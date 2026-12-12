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
#     with Receiver(radio, sets=1280) as rx:
#         radio.tone(1, 6)                      # the chip's own tone
#         for counters, samples in rx.chunks(seconds=10):
#             ...                               # samples: (packets, sets, 2)
#
#     with Downmixed(radio, offset=480e3, decimation=32) as dmx:
#         for counter, samples in dmx.packets():
#             ...                               # samples: (frames, 2)
#
# Entered, it switches the transmitters on (the chip's tone goes out
# through them, the stream itself sends nothing) and has the board send
# both receivers' samples to this computer, in packets of `sets` sample
# sets. Each packet carries the sample counter of its first set, so a
# program knows the exact instant of every sample, also after a packet
# lost on the way; `lost` counts those. Left, it switches both off again.
#
# Keeping up: two receivers at 15.36 MSPS are 30.72 million samples a
# second. A thread of its own reads the datagrams and checks their
# headers, nothing more; the program's thread unpacks them a batch at a
# time with duplex.py's decode(), several times faster than the client's
# general reader.

import queue
import threading
import time

import numpy as np

from bitqan.downmix.packets import HEADER_SIZE as DOWNMIX_HEADER_SIZE, SAMPLE_SIZE as DOWNMIX_SAMPLE_SIZE
from zesdr_client.downmix import Downmix
from zesdr_client.iq import IQ, IQ_DATAGRAM_SIZE, header, sound
from bitqan.iqstream.packets import IQ_HEADER_SIZE, IQ_SAMPLE_SIZE, channel_count

from .duplex import decode

RECEIVE_BOTH = 3                        # The channel mask of RX1 and RX2.
RECEIVE_PEAK_SETS = 50_000              # Sample sets read to find the peaks.
RECEIVE_BATCH = 64                      # Packets the reader hands over at once.
RECEIVE_POLL = 0.01                     # Seconds the reader waits for a packet.
RECEIVE_QUEUE = 2048                    # Batches waiting at most.
RECEIVE_SILENCE = 2.0                   # Seconds without a packet before TimeoutError.


class Receiver:
    """The receivers of `radio` (mask RECEIVE_BOTH, or 1 for RX1) streamed
    to this computer in packets of `sets`, as a context manager."""

    def __init__(self, radio, sets=None, mask=RECEIVE_BOTH, checks=True):
        """Takes the radio (holding the lease), the packet size (None: as
        many sets as the SDR's MTU lets a packet hold), the channels, and
        whether the network checks run and say what to mend (not worth it
        for a short read that does not mind a lost packet)."""
        self.iq, self.sets, self.mask = IQ(radio, checks=checks), sets, mask
        self.channels, self.lost, self.rate = channel_count(mask), 0, None

    def __enter__(self):
        """Slot 1 to this computer (the network checks run and say what to
        mend), the transmitters on, the receivers streaming."""
        self.iq.__enter__()
        try:
            self.rate = self.iq.radio.rx.rate
            self.sets = self.sets or self.iq.max_sets(self.mask)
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

    def chunks(self, seconds):
        """(counters, samples) of the packets that arrive over `seconds` of
        the sample counter, a batch at a time: the counter of each packet's
        first set, and the samples as (packets, sets, channels). Packets
        lost on the way are counted in `lost`. TimeoutError when none
        comes for RECEIVE_SILENCE seconds."""
        self.iq.drain()
        batches, stop = queue.Queue(RECEIVE_QUEUE), threading.Event()
        reader = threading.Thread(target=self.read, args=(batches, stop), daemon=True)
        reader.start()
        first = expected = None
        try:
            while True:
                try:
                    got = batches.get(timeout=RECEIVE_SILENCE)
                except queue.Empty:
                    raise TimeoutError(f"no packet from the board for {RECEIVE_SILENCE} s") from None
                counters = np.array([c for c, _ in got], dtype=np.int64)
                if first is None:
                    first = expected = int(counters[0])
                self.lost += int((counters[-1] + self.sets - expected) // self.sets) - len(got)
                expected = int(counters[-1]) + self.sets
                data = b"".join(d[IQ_HEADER_SIZE:] for _, d in got)
                samples = decode(data, len(got) * self.sets * self.channels)
                yield counters, samples.reshape(len(got), self.sets, self.channels)
                if expected - first >= seconds * self.rate:
                    return
        finally:
            stop.set()
            reader.join()

    def read(self, batches, stop):
        """The reader's thread: sound sample packets of `sets` sets, as
        (counter, datagram), handed over in batches until `stop`; a batch
        that finds no room is counted in `lost` by the gap it leaves."""
        sock, batch = self.iq.socket, []
        sock.settimeout(RECEIVE_POLL)
        size = IQ_HEADER_SIZE + self.sets * self.channels * IQ_SAMPLE_SIZE
        while not stop.is_set():
            try:
                datagram = sock.recv(IQ_DATAGRAM_SIZE)
            except TimeoutError:
                datagram = None
            if datagram is not None:
                fields = header(datagram)
                if fields is not None and sound(fields, len(datagram)) and len(datagram) == size:
                    batch.append((fields["counter"], datagram))
            if len(batch) >= RECEIVE_BATCH or (batch and datagram is None):
                try:
                    batches.put_nowait(batch)
                except queue.Full:
                    pass
                batch = []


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
