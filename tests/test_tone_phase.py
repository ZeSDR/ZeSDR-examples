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
# Downmixed counts the gaps in its packets' counters.

import pathlib
import unittest
from types import SimpleNamespace

import numpy as np

from common.receive import Downmixed
from tests import load

tp = load(pathlib.Path(__file__).resolve().parents[1] / "examples" / "tone-phase" / "tone_phase.py", "tone_phase")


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


if __name__ == "__main__":
    unittest.main()
