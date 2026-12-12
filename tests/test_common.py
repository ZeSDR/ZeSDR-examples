#
# test_common.py: the shared helpers, without a board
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
# decode() reads what the client's reader reads; MonoWav makes new files
# only and finishes their header; level() finds the gains against a
# simulated loop, one pair or two, and never raises the transmitters
# above their safe limit.

import contextlib
import io
import os
import tempfile
import unittest
import wave
from types import SimpleNamespace

import numpy as np

from zesdr_client.iq import pack, unpack

from common import levels
from common.duplex import decode
from common.run import RUN_FAILED, RUN_INTERRUPTED, run
from common.wavfile import MonoWav



class Decode(unittest.TestCase):
    def test_as_the_reader(self):
        """Every 12-bit value of I and Q, at its ends too, as the client's
        reader reads it."""
        rng = np.random.default_rng(2)
        i = np.concatenate([[-2047, 2047, 0, -1, 1], rng.integers(-2047, 2048, 10000)])
        q = np.concatenate([[2047, -2047, -1, 0, 1], rng.integers(-2047, 2048, 10000)])
        body = pack((i + 1j * q) / 2047)
        np.testing.assert_array_equal(decode(body, len(i)), unpack(body, 1, len(i)))


class Wav(unittest.TestCase):
    def test_new_file_finished(self):
        """The header's length is what was written; values beyond full
        scale clipped and counted."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.wav")
            with MonoWav(path, 24000) as w:
                w.write(np.linspace(-1, 1, 1000))
                w.write([2.0, -3.0])
            self.assertEqual((w.frames, w.clipped), (1002, 2))
            with wave.open(path) as r:
                self.assertEqual((r.getnchannels(), r.getsampwidth(), r.getframerate(), r.getnframes()),
                                 (1, 2, 24000, 1002))
                pcm = np.frombuffer(r.readframes(1002), "<i2")
            self.assertEqual((pcm[0], pcm[999], pcm[1000], pcm[1001]), (-32767, 32767, 32767, -32767))

    def test_finished_on_interrupt(self):
        """Ctrl-C inside the block: the file is still whole."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.wav")
            with self.assertRaises(KeyboardInterrupt), MonoWav(path, 24000) as w:
                w.write(np.zeros(480))
                raise KeyboardInterrupt
            with wave.open(path) as r:
                self.assertEqual(r.getnframes(), 480)

    def test_length(self):
        """With a length, exactly that many samples, however they come."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.wav")
            with MonoWav(path, 24000, length=0.5) as w:
                while not w.full:
                    w.write(np.zeros(5000))
                w.write(np.zeros(10))
            with wave.open(path) as r:
                self.assertEqual(r.getnframes(), 12000)

    def test_directory_made(self):
        """A directory that is missing is made."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "recordings", "out.wav")
            with MonoWav(path, 24000) as w:
                w.write(np.zeros(10))
            self.assertTrue(os.path.isfile(path))

    def test_existing_refused(self):
        """An existing file is left as it is."""
        with tempfile.NamedTemporaryFile() as f:
            f.write(b"keep")
            f.flush()
            with self.assertRaises(FileExistsError):
                MonoWav(f.name, 24000)
            f.seek(0)
            self.assertEqual(f.read(), b"keep")


class Loop:
    """A radio and a stream that stand in for cables from TX1 to RX1 and
    TX2 to RX2 of `losses_db` (negative: a gain), each receiver clipping
    at full scale. `tx_gains` keeps every transmit gain set."""

    def __init__(self, *losses_db, noise=1e-4):
        self.losses_db, self.noise, self.tx_gains = losses_db, noise, []
        self.rx_gains = [None] * len(losses_db)
        loop = self

        class TxPath:
            @property
            def gain(self):
                return loop.tx

            @gain.setter
            def gain(self, db):
                loop.tx = db
                loop.tx_gains.append(db)

        class RxPath:
            @property
            def gain(self):
                return loop.rx_gains[0]

            @gain.setter
            def gain(self, db):
                loop.rx_gains[:] = [db] * len(loop.rx_gains)

            def set_gain(self, db, channel):
                loop.rx_gains[channel - 1] = db

        self.tx = None
        self.radio = SimpleNamespace(tx=TxPath(), rx=RxPath())

    def play_once(self, packet):
        sent = [packet] if np.ndim(packet) == 1 else [packet[:, c] for c in range(packet.shape[1])]
        columns = [x * 10**((self.tx + gain - loss) / 20) + self.noise
                   for x, gain, loss in zip(sent, self.rx_gains, self.losses_db)]
        r = columns[0] if len(columns) == 1 else np.stack(columns, axis=1)
        return np.clip(r.real, -1, 1) + 1j * np.clip(r.imag, -1, 1)


class Levels(unittest.TestCase):
    def setUp(self):
        self.packet = (0.8 * np.exp(2j * np.pi * np.arange(2976) * 23 / 2976)).astype(np.complex64)

    def search(self, *losses_db):
        loop = Loop(*losses_db)
        packet = self.packet if len(losses_db) == 1 else np.stack([self.packet] * 2, axis=1)
        found = levels.level(loop.radio, loop, packet)
        self.assertLessEqual(max(loop.tx_gains), levels.TX_GAIN_MAX)
        return found

    def test_through_an_attenuator(self):
        """A 10 dB attenuator behind a 15 dB amplifier: the receiver finds
        80 % with TX1 at its safe limit."""
        found = self.search(10 - 15)
        self.assertTrue(found.reached)
        self.assertEqual(found.tx_gain, levels.TX_GAIN_MAX)
        self.assertAlmostEqual(found.peaks[0], 0.8, delta=0.8 * 0.13)

    def test_too_loud(self):
        """A loop so loud that RX1 at 0 dB clips: TX1 comes down."""
        found = self.search(-60)
        self.assertTrue(found.reached)
        self.assertEqual(found.rx_gains, (levels.RX_GAIN_MIN,))
        self.assertLess(found.tx_gain, levels.TX_GAIN_MAX)

    def test_no_cable(self):
        """Nothing comes back: RX1 at its most, TX1 not raised, not
        reached."""
        found = self.search(200)
        self.assertFalse(found.reached)
        self.assertEqual(found.rx_gains, (levels.RX_GAIN_MAX,))
        self.assertEqual(found.tx_gain, levels.TX_GAIN_MAX)

    def test_two_pairs(self):
        """Two pairs 11 dB apart (one without its attenuator): each
        receiver its own gain, 11 dB apart, both at 80 %."""
        found = self.search(-5, 6)
        self.assertTrue(found.reached)
        self.assertEqual(found.tx_gain, levels.TX_GAIN_MAX)
        self.assertAlmostEqual(found.rx_gains[1] - found.rx_gains[0], 11, delta=1)
        for peak in found.peaks:
            self.assertAlmostEqual(peak, 0.8, delta=0.8 * 0.13)


class Run(unittest.TestCase):
    def errors(self, error):
        """run() of a main() that raises `error`: the exit status and what
        went to standard error."""
        def main():
            raise error
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as end:
            run(main)
        return end.exception.code, stderr.getvalue()

    def test_user_error_one_line(self):
        """A board out of reach: one Error line, the hint, status 1."""
        code, text = self.errors(ConnectionError("cannot reach the radio server at localhost:443"))
        self.assertEqual(code, RUN_FAILED)
        self.assertIn("cannot reach the radio server", text)
        self.assertIn("--board", text)
        self.assertNotIn("Traceback", text)

    def test_ctrl_c_quiet(self):
        """Ctrl-C: status 130, nothing printed."""
        self.assertEqual(self.errors(KeyboardInterrupt()), (RUN_INTERRUPTED, ""))

    def test_bug_keeps_its_traceback(self):
        """Anything else is a bug: it goes through unchanged."""
        with self.assertRaises(ZeroDivisionError):
            run(lambda: 1 / 0)


if __name__ == "__main__":
    unittest.main()
