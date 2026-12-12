#
# test_duplex.py: DuplexStream against a stand-in board on the loopback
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
# The stand-in keeps a board's sample counter by this computer's clock
# and answers every timed packet once it has played, with a reply of the
# same counter and samples, as full duplex does; it leaves out every
# DROP_EVERY-th. The stream must send every packet in time (none
# skipped), hand over every reply that came, in order, its samples
# intact, and count the left-out packets as missing where they were. The
# rate is lower than the example's, so that the stand-in, in Python and
# in the test's process, keeps up.

import socket
import threading
import time
import unittest
from types import SimpleNamespace

import numpy as np

from zesdr_client.iq import IQ, header, header_of, pack
from bitqan.iqstream.packets import IQ_HEADER_SIZE

from common.duplex import DuplexStream, decode

DROP_EVERY = 50                         # The stand-in leaves out every 50th packet.
REPLIES = 3000                          # Replies the test reads.
RATE = 3.84e6
COUNTER = 1000                          # The stand-in's counter at its start.


class StandIn:
    """A board's IQ stream in full duplex on a UDP socket of the
    loopback: every packet echoed with its counter, but every
    DROP_EVERY-th. `dropped` lists the counters left out."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.001)
        self.dropped, self.late, self.stop = [], 0, threading.Event()
        self.started = time.monotonic()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def counter(self):
        """The stand-in's sample counter now."""
        return COUNTER + int((time.monotonic() - self.started) * RATE)

    def run(self):
        seen, waiting = 0, []
        while not self.stop.is_set():
            # Packets taken as they come; one already past its instant late.
            try:
                datagram, peer = self.sock.recvfrom(65535)
                fields = header(datagram)
                if fields["counter"] < self.counter():
                    self.late += 1
                else:
                    waiting.append((fields, datagram, peer))
            except TimeoutError:
                pass

            # Those played to their end answered, but every DROP_EVERY-th.
            while waiting and waiting[0][0]["counter"] + waiting[0][0]["sets"] <= self.counter():
                fields, datagram, peer = waiting.pop(0)
                seen += 1
                if seen % DROP_EVERY == 0:
                    self.dropped.append(fields["counter"])
                    continue
                self.sock.sendto(header_of(fields["sets"], fields["counter"], 1) + datagram[IQ_HEADER_SIZE:],
                                 peer)

    def close(self):
        self.stop.set()
        self.thread.join()
        self.sock.close()


class Radio:
    """The radio's requests the stream makes, stood in for."""

    def __init__(self, board):
        self.tx, self.board = SimpleNamespace(rate=RATE), board

    def request(self, name, **fields):
        assert name == "stream_get", name
        return SimpleNamespace(counter=self.board.counter(), tx_free_kb=65535, tx_late=self.board.late,
                               tx_overflow=0)


class Duplex(unittest.TestCase):
    def setUp(self):
        self.board = StandIn()
        self.board.thread.start()
        stream = DuplexStream(Radio(self.board))
        stream.iq = IQ(stream.radio, checks=False)
        stream.iq.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        stream.iq.socket.connect(self.board.sock.getsockname())
        stream.rate = RATE
        self.stream = stream

    def tearDown(self):
        self.stream.stop()
        self.stream.iq.socket.close()
        self.board.close()

    def test_replies(self):
        """Every reply in order, intact; the gaps where the stand-in left
        packets out, counted as missing."""
        n = np.arange(2976)
        packet = (0.8 * np.exp(2j * np.pi * ((23 * n) % 2976) / 2976)).astype(np.complex64)
        expected = decode(pack(packet), len(packet))

        indices, missing = [], 0
        for block in self.stream.replies(packet):
            self.assertEqual(block.samples.shape[1], len(packet))
            np.testing.assert_array_equal(block.samples, np.broadcast_to(expected, block.samples.shape))
            if indices:
                self.assertEqual(block.index - block.missing, indices[-1] + 1)
            indices += range(block.index, block.index + len(block.samples))
            missing += block.missing
            if len(indices) >= REPLIES:
                break

        # None late, none skipped; the left-out packets, those before the
        # last reply, are the gaps.
        stats = self.stream.stats()
        self.assertEqual((stats["late"], stats["skipped"], stats["dropped"]), (0, 0, 0))
        first = min(c for c in self.board.dropped)              # Packet DROP_EVERY - 1.
        sets = len(packet)
        start = first - (DROP_EVERY - 1) * sets
        dropped = [(c - start) // sets for c in self.board.dropped if (c - start) // sets < indices[-1]]
        self.assertEqual(sorted(set(range(indices[-1] + 1)) - set(indices)), dropped)
        self.assertEqual(missing, len(dropped))
        self.assertEqual(stats["missing"], missing)
        self.assertGreaterEqual(stats["sent"], len(indices) + missing)
        self.assertIsNone(self.stream.thread)            # The sender stopped with the loop.


if __name__ == "__main__":
    unittest.main()
