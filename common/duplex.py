#
# duplex.py: one packet played back to back on TX1, and what RX1
# received at the same instants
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
# Full duplex: the board plays every packet of samples it is sent at the
# instant of the sample counter the packet names, and for every packet it
# plays it sends back a packet of what RX1 received at exactly the same
# instants. An example sees none of the packets; it writes
#
#     with DuplexStream(radio) as stream:
#         reply = stream.play_once(packet)          # one packet, at once
#         for block in stream.replies(packet):      # back to back, for ever
#             block.samples                         # (packets, sets) complex
#
# `block.samples` holds the replies of consecutive packets, a row each,
# complex64 at full scale 1.0, so that one NumPy operation works on many
# packets at once. `block.index` is the number of its first packet since
# the start, `block.missing` the packets lost just before it (on the
# network, or played late): time goes on through them, and an example
# that keeps a clock fills them.
#
# What happens underneath, for the curious:
#
# - Two threads. A thread of its own sends the packets and reads the
#   replies; the example's thread unpacks and works on them. Python runs
#   one thread at a time, but a thread waiting for the network, or inside
#   most of NumPy, lets the other run.
# - Timed packets. Packet k plays at counter `start + k * sets`: back to
#   back, with no gap and no overlap, however unevenly they travel. They
#   are sent DUPLEX_LEAD seconds ahead of the board's clock, which the
#   sender estimates from the latest reply's counter and the time since it
#   came. Too little lead and a hiccup of this computer makes a packet
#   late; too much and it takes that long to stop.
# - Flow control. Every packet the board sends announces how much room its
#   ring has left (free_kb); the sender never sends more than that.
# - The board's link. The board's port runs at a gigabit, this computer's
#   may run faster (2.5 Gbit/s). A burst sent faster than the board's
#   link is squeezed into a switch's small buffer, which drops what does
#   not fit: every second packet, at 2.5 against 1. So the sender never
#   sends faster than DUPLEX_LINK_MBIT on the wire (a token bucket: the
#   right to send grows with time, at most DUPLEX_BURST packets ahead).
# - Falling behind. Should this computer stall (another program, the
#   garbage collector), packets would arrive after their instant and be
#   dropped by the board. The sender skips them instead, so that the next
#   packets are on time; the example sees them in `missing`.
# - Unpacking. A sample is 3 bytes: I and Q, 12 bits each, as the format
#   of the IQ stream describes. decode() reads them with a few whole-array
#   NumPy operations, taking where each field sits from that description,
#   about three times faster than the general reader.

import queue
import threading
import time
from collections import namedtuple

import numpy as np

from zesdr_client.iq import IQ, IQ_DATAGRAM_SIZE, IQ_FULL_SCALE, header, header_of, pack, sound
from bitqan.iqstream.packets import IQ_FREE_UNIT, IQ_HEADER_SIZE, IQ_READER, channel_count

from .radio import RADIO_CHANNEL

DUPLEX_MASK = 1 << (RADIO_CHANNEL - 1)  # The channel mask of RX1 and TX1.
DUPLEX_BOTH = 3                         # The channel mask of both pairs (2R2T).
DUPLEX_START = 0.1                      # Seconds from now to the first packet's instant.
DUPLEX_LEAD = 0.1                       # Seconds of samples sent ahead of the board's clock.
DUPLEX_IN_TIME = 0.01                   # Seconds a packet is sent before its instant at least.
DUPLEX_POLL = 0.001                     # Seconds the sender waits for a reply.
DUPLEX_LINK_MBIT = 950                  # Mbit/s on the wire the sender keeps below.
DUPLEX_BURST = 4                        # Packets the sender sends back to back at most.
DUPLEX_BATCH = 32                       # Replies the sender hands over at once.
DUPLEX_QUEUE = 1024                     # Batches waiting for the example at most.
DUPLEX_BLOCK = 1024                     # Packets in one block for the example at most.
DUPLEX_SILENCE = 2.0                    # Seconds without a reply before TimeoutError.
DUPLEX_ONCE_TIMEOUT = 0.5               # Seconds play_once() waits for its reply.
DUPLEX_COUNTS_EVERY = 1.0               # Seconds between two readings of the board's counts.
# Bytes on the wire around a UDP payload: IPv4 and UDP's headers (28),
# Ethernet's (14), its checksum (4), preamble (8) and the gap between two
# frames (12).
DUPLEX_WIRE_SIZE = 28 + 14 + 4 + 8 + 12

# Replies of consecutive packets, a row each; see the top of the file.
Block = namedtuple("Block", "index samples missing")


def decode(data, count):
    """`count` samples of one channel from the bytes `data`, complex64 at
    full scale 1.0: each record's bytes joined into one integer (the
    first byte lowest), then each field (I, Q) shifted up to the top of
    32 bits and back down, which keeps its sign. Where the fields sit is
    the IQ stream format's own description, IQ_READER.sample."""
    record = IQ_READER.sample
    raw = np.frombuffer(data, np.uint8, count * record.size).reshape(count, record.size)
    word = np.zeros(count, np.int32)
    for byte in range(record.size):
        word |= raw[:, byte].astype(np.int32) << (8 * byte)
    samples = np.empty(count, np.complex64)
    for place, part in zip(record.places, (samples.real, samples.imag)):
        bits = place.field.bits
        part[:] = (word << (32 - place.bit - bits)) >> (32 - bits)
    samples *= np.float32(1 / IQ_FULL_SCALE)
    return samples


class DuplexStream:
    """The IQ stream of `radio` in full duplex on RX1 and TX1 (`mask`
    DUPLEX_MASK) or on both pairs (DUPLEX_BOTH, the radio in 2R2T), as a
    context manager; see the top of the file. `max_sets` is the most
    sets one packet holds (2985 of one channel at an MTU of 9000, 485 at
    1500; half as many of two). With two channels, a packet and a reply
    have a row a set, a column a channel."""

    def __init__(self, radio, mask=DUPLEX_MASK):
        """Takes the radio (a zesdr_client Radio holding the lease) and the
        channels."""
        self.radio, self.iq, self.mask = radio, IQ(radio), mask
        self.channels = channel_count(mask)
        self.max_sets, self.rate = None, None
        self.thread, self.stop_event, self.failure = None, threading.Event(), None
        self.batches = queue.Queue(DUPLEX_QUEUE)
        # Each count is written by one thread alone: the sender counts what
        # it sent, received, skipped, dropped and refused, the example's
        # side the replies it was given, the packets missing and the stray
        # replies (from before the start, or out of step).
        self.counts = {"sent": 0, "received": 0, "skipped": 0, "dropped": 0, "refused": 0,
                       "replies": 0, "missing": 0, "stray": 0}
        self.board, self.board_read = None, 0.0
        self.last = (time.monotonic(), dict(self.counts))
        self.packet_size = 0

    def __enter__(self):
        """Slot 1 to this computer (the network checks run and say what to
        mend), full duplex on, RX1 received, the stream as TX1's source."""
        self.iq.__enter__()
        try:
            self.iq.stream_duplex(True)
            self.iq.stream_rx(self.mask)
            self.iq.stream_tx(True)
            self.max_sets = self.iq.max_sets(self.mask)
            self.rate = self.radio.tx.rate
        except BaseException as e:
            self.iq.__exit__(type(e), e, e.__traceback__)
            raise
        return self

    def __exit__(self, *exc):
        """The sender stopped, then transmit, full duplex and slot 1 off."""
        self.stop()
        return self.iq.__exit__(*exc)

    def play_once(self, packet):
        """`packet` (complex samples, full scale 1.0) played at once, and
        what RX1 received meanwhile, as many samples."""
        self.iq.drain()
        return self.iq.duplex(packet, self.mask, timeout=DUPLEX_ONCE_TIMEOUT)

    def replies(self, packet):
        """`packet` played back to back from DUPLEX_START seconds on, for
        as long as this is iterated: Blocks of the replies. TimeoutError
        when none comes for DUPLEX_SILENCE seconds."""
        sets = len(packet)
        datagram_body = pack(packet, self.mask)            # Packed once: only the header changes.
        self.packet_size = IQ_HEADER_SIZE + len(datagram_body)

        # The board's clock and room now; the first packet's instant.
        now = self.radio.request("stream_get")
        start = now.counter + round(DUPLEX_START * self.rate)
        self.iq.drain()
        self.iq.space = now.tx_free_kb * IQ_FREE_UNIT
        self.last = (time.monotonic(), dict(self.counts))

        self.stop_event.clear()
        self.failure = None
        self.thread = threading.Thread(target=self.sender, name="duplex",
                                       args=(sets, datagram_body, start, now.counter), daemon=True)
        self.thread.start()
        try:
            yield from self.blocks(sets, start)
        finally:
            self.stop()

    def stop(self):
        """The sender stopped and waited for."""
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join()
            self.thread = None

    def sender(self, *args):
        """The sender's thread: send_and_receive(), what ends it kept for
        the example's side to raise."""
        try:
            self.send_and_receive(*args)
        except BaseException as e:
            self.failure = e

    def send_and_receive(self, sets, body, start, counter):
        """The sender's thread: packets sent DUPLEX_LEAD ahead of the
        board's clock, as the board's room and link allow; replies read, checked
        and handed over in batches. Its clock is the board's `counter` at
        this moment, then each reply's."""
        sock, iq = self.iq.socket, self.iq
        sock.settimeout(DUPLEX_POLL)
        lead, in_time = round(DUPLEX_LEAD * self.rate), round(DUPLEX_IN_TIME * self.rate)
        anchor, anchor_time = counter, time.monotonic()
        k, batch = 0, []
        per_second = DUPLEX_LINK_MBIT * 1e6 / ((self.packet_size + DUPLEX_WIRE_SIZE) * 8)
        tokens, filled = 1.0, time.monotonic()
        while not self.stop_event.is_set():
            # The right to send, grown with the time since.
            now = time.monotonic()
            tokens, filled = min(tokens + (now - filled) * per_second, DUPLEX_BURST), now

            # The board's counter now, estimated; packets due within the lead.
            board_now = anchor + (now - anchor_time) * self.rate
            if start + k * sets < board_now + in_time:
                behind = int((board_now + in_time - start) // sets) + 1 - k
                self.counts["skipped"] += behind
                k += behind
            while tokens >= 1 and start + k * sets < board_now + lead and iq.take(self.packet_size):
                sock.send(header_of(sets, start + k * sets, self.mask) + body)
                self.counts["sent"] += 1
                tokens -= 1
                k += 1

            # One reply, or a short wait for it.
            try:
                datagram = sock.recv(IQ_DATAGRAM_SIZE)
            except TimeoutError:
                datagram = None
            if datagram is not None:
                fields = header(datagram)
                if fields is not None:
                    iq.heard(fields)
                if fields is None or not sound(fields, len(datagram)) or len(datagram) != self.packet_size:
                    self.counts["refused"] += 1
                else:
                    self.counts["received"] += 1
                    anchor, anchor_time = fields["counter"] + sets, time.monotonic()
                    batch.append((fields["counter"], datagram))

            # Handed over in batches, or what there is after a quiet wait.
            if len(batch) >= DUPLEX_BATCH or (batch and datagram is None):
                try:
                    self.batches.put_nowait(batch)
                except queue.Full:
                    self.counts["dropped"] += len(batch)
                batch = []

    def blocks(self, sets, start):
        """The example's side: batches taken as they come, unpacked
        together, cut into Blocks of consecutive packets."""
        expected = 0                            # The index of the next packet's reply.
        while True:
            got = self.take_batches()
            index = np.array([(counter - start) // sets for counter, _ in got])
            fits = np.array([(counter - start) % sets == 0 for counter, _ in got]) & (index >= expected)
            self.counts["stray"] += int(np.count_nonzero(~fits))
            if not fits.any():
                continue
            index = index[fits]
            data = b"".join(datagram[IQ_HEADER_SIZE:] for (_, datagram), ok in zip(got, fits) if ok)
            shape = (len(index), sets) if self.channels == 1 else (len(index), sets, self.channels)
            samples = decode(data, len(index) * sets * self.channels).reshape(shape)
            self.counts["replies"] += len(index)

            # Cut where packets are missing: each run of them a Block.
            cuts = np.flatnonzero(np.diff(index) != 1) + 1
            for first, rows in zip(np.split(index, cuts), np.split(samples, cuts)):
                missing = int(first[0]) - expected
                self.counts["missing"] += missing
                expected = int(first[-1]) + 1
                yield Block(int(first[0]), rows, missing)

    def take_batches(self):
        """The batches waiting, at least one and at most DUPLEX_BLOCK
        packets' worth, joined; TimeoutError after DUPLEX_SILENCE seconds
        without one, RuntimeError (from its cause) when the sender
        failed."""
        end = time.monotonic() + DUPLEX_SILENCE
        while True:
            if self.failure is not None:
                raise RuntimeError("the duplex stream's sender failed") from self.failure
            try:
                got = self.batches.get(timeout=DUPLEX_POLL)
                break
            except queue.Empty:
                if time.monotonic() > end:
                    raise TimeoutError(f"no reply from the board for {DUPLEX_SILENCE} s") from None
        while len(got) < DUPLEX_BLOCK:
            try:
                got += self.batches.get_nowait()
            except queue.Empty:
                break
        return got

    def stats(self):
        """The stream's figures since it started, for a live line: the
        counts (sent, received, skipped, dropped, refused; replies,
        missing, stray: see __init__), the
        rates since the last call (`tx_mbit`, `rx_mbit`: Mbit/s on the
        wire), `queued` batches, and the board's own counts (`late`,
        `overflow`: packets it played late or had no room for), read at
        most every DUPLEX_COUNTS_EVERY seconds."""
        now = time.monotonic()
        then, before = self.last
        seconds = max(now - then, 1e-9)
        wire_bits = (self.packet_size + DUPLEX_WIRE_SIZE) * 8 / 1e6
        figures = dict(self.counts)
        figures["tx_mbit"] = (figures["sent"] - before["sent"]) * wire_bits / seconds
        figures["rx_mbit"] = (figures["received"] - before["received"]) * wire_bits / seconds
        figures["queued"] = self.batches.qsize()
        self.last = (now, dict(self.counts))

        if now - self.board_read >= DUPLEX_COUNTS_EVERY:
            self.board, self.board_read = self.radio.request("stream_get"), now
        figures["late"] = self.board.tx_late if self.board else 0
        figures["overflow"] = self.board.tx_overflow if self.board else 0
        return figures
