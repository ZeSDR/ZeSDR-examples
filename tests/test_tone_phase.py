#
# test_tone_phase.py: the tone-phase example and its Receiver, without a board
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
# measure() averages the downmixed samples across packets of any length;
# phase() cancels what both receivers share and unwraps across batches;
# Downmixed counts the gaps in its packets' counters. The Receiver,
# against a stand-in board on the loopback that sends packets of both
# channels and leaves some out, hands over every packet that came with
# its counter and samples intact, and counts the rest as lost.

import pathlib
import socket
import threading
import unittest
from types import SimpleNamespace

import numpy as np

from zesdr_client.iq import IQ, header_of, pack

from common.receive import Downmixed, Receiver
from tests import load

tp = load(pathlib.Path(__file__).resolve().parents[1] / "examples" / "tone-phase" / "tone_phase.py", "tone_phase")


def received(counters, phis, sets=1280, period=32):
    """Both receivers' raw packets of the chip's tone, starting at
    `counters`, with the phases `phis` (one per receiver): for the
    Receiver's stand-in board."""
    n = np.asarray(counters)[:, None] + np.arange(sets)
    tone = np.exp(2j * np.pi * (n % period) / period)
    return np.stack([0.5 * np.exp(1j * phi) * tone for phi in phis], axis=2)


class Measure(unittest.TestCase):
    def test_averages_across_packets(self):
        """Downmixed packets of uneven lengths: every AVERAGE samples one
        measurement, the remainder carried into the next packet, nothing
        lost or counted twice."""
        x = np.stack([np.arange(1000) + 0j, -np.arange(1000) + 0j], axis=1)
        pending, out = np.empty((0, 2), complex), []
        for a, b in ((0, 7), (7, 300), (300, 301), (301, 1000)):
            h, pending = tp.measure(pending, x[a:b])
            out.append(h)
        out = np.concatenate(out)
        whole = 1000 // tp.AVERAGE
        self.assertEqual(len(out), whole)
        self.assertEqual(len(pending), 1000 - whole * tp.AVERAGE)
        np.testing.assert_allclose(out, x[:whole * tp.AVERAGE].reshape(whole, tp.AVERAGE, 2).mean(axis=1))


class Phase(unittest.TestCase):
    def test_shared_cancels_across_batches(self):
        """Both receivers turned alike by several radians, RX2 (the long
        cable) also by a small move, in uneven batches: the difference, unwrapped
        continuously, is the move plus the constant angle between the
        two, with no step at a batch's joint."""
        t = np.arange(4000) / 1000
        shared = 5 * np.sin(2 * np.pi * 0.5 * t)
        move = 1e-3 * np.sin(2 * np.pi * 3 * t)
        h = np.stack([np.exp(1j * (shared + 2.0)), np.exp(1j * (shared + move + 0.3))], axis=1)
        last, out = None, []
        for a, b in ((0, 1), (1, 999), (999, 2500), (2500, 4000)):
            phi = tp.phase(h[a:b], last)
            last = phi[-1]
            out.append(phi)
        out = np.concatenate(out)
        np.testing.assert_allclose(out - out[0], move - move[0], atol=1e-9)


class DownmixedGaps(unittest.TestCase):
    def test_gaps_counted(self):
        """Packets whose counters jump are counted as gaps; the samples of
        both streams come out as (frames, 2); the bytes and samples that
        arrived are counted."""
        frames = [SimpleNamespace(counter=c, streams={0: np.ones(4), 1: 2 * np.ones(4)})
                  for c in (0, 128, 256, 640, 768, 1280)]
        dmx = Downmixed.__new__(Downmixed)
        dmx.dmx, dmx.decimation, dmx.gaps, dmx.bytes, dmx.samples = frames, 32, 0, 0, 0
        got = list(dmx.packets())
        self.assertEqual(dmx.gaps, 2)
        self.assertEqual(got[0][1].shape, (4, 2))
        self.assertEqual([c for c, _ in got], [0, 128, 256, 640, 768, 1280])
        self.assertEqual((dmx.bytes, dmx.samples), (6 * (16 + 4 * 2 * 4), 24))


class StandIn:
    """A board sending both channels' packets of `sets` sets to a socket,
    their counters from `first` on, every DROP-th left out."""
    DROP = 7

    def __init__(self, sets, first, count):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sets, self.first, self.count, self.peer = sets, first, count, None
        self.samples = received(first + sets * np.arange(count), [0.4, -1.2])
        self.dropped = [k for k in range(count) if k % self.DROP == self.DROP - 1]

    def send(self, peer):
        for k in range(self.count):
            if k not in self.dropped:
                self.sock.sendto(header_of(self.sets, self.first + k * self.sets, 3) + pack(self.samples[k], 3), peer)


class ReceiverTest(unittest.TestCase):
    def test_packets_and_losses(self):
        """Every packet that came, with its counter and samples; the left-
        out ones counted as lost."""
        sets, first, count = 1280, 5000, 200
        board = StandIn(sets, first, count)
        rx = Receiver(SimpleNamespace(), sets)
        rx.iq = IQ(SimpleNamespace(), checks=False)
        rx.iq.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx.iq.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16 << 20)
        rx.iq.socket.bind(("127.0.0.1", 0))
        rx.iq.socket.connect(board.sock.getsockname())
        rx.rate = sets * (count - 1) * 1.0          # So that the run ends with the last packet.
        sender = threading.Timer(0.05, board.send, args=(rx.iq.socket.getsockname(),))
        sender.start()
        try:
            got = list(rx.chunks(1.0))
        finally:
            sender.join()
            rx.iq.socket.close()
            board.sock.close()
        counters = np.concatenate([c for c, _ in got])
        samples = np.concatenate([x for _, x in got])
        kept = [k for k in range(count) if k not in board.dropped]
        np.testing.assert_array_equal(counters, first + sets * np.array(kept))
        np.testing.assert_allclose(samples, board.samples[kept], atol=1 / 2047)
        self.assertEqual(rx.lost, len([k for k in board.dropped if k < kept[-1]]))


if __name__ == "__main__":
    unittest.main()
