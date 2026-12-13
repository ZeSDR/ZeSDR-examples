#
# test_stream.py: the continuous stream of frames, without a board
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
# A replay gives a recording's frames whole, in order, from the first
# wait() on, with the counters its name gives, at the sample rate's pace
# when asked. Live, a stand-in
# board on the loopback sends packets from a counter between two frames,
# with one lost and a whole frame's gap: the frames start at a frame's
# counter, keep their counters consecutive, hold zeros where samples are
# missing, count the packets lost, and are recorded under the first
# frame's counter. A hook's error comes back; a hook may unsubscribe
# itself. Transmitted samples reach the board in packets for consecutive
# counters, and are refused without a transmitter or without room.

import os
import pathlib
import socket
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace

import numpy as np

from zesdr_client.iq import IQ_FULL_SCALE, header_of, pack, parse

from common.stream import STREAM_RAW, Memory, Recording, Stream

FRAME, SETS, RATE = 1024, 256, 10240.0


def recording(directory, counter, frames, extra=0):
    """A recording of `frames` whole frames (and `extra` samples more) as
    PREFIX-COUNTER.cs16 in `directory`: (its path, its samples)."""
    rng = np.random.default_rng(7)
    pairs = rng.integers(-2047, 2048, size=(frames * FRAME + extra, 2)).astype("<i2")
    path = pathlib.Path(directory) / f"sky-{counter}.cs16"
    path.write_bytes(pairs.tobytes())
    return path, (pairs[:, 0] + 1j * pairs[:, 1]) / IQ_FULL_SCALE


class Replay(unittest.TestCase):
    def test_frames_and_counters(self):
        """Every whole frame, in order, as the file holds it, its counter the
        name's plus its place; the samples beyond the last whole frame left."""
        with tempfile.TemporaryDirectory() as directory:
            path, samples = recording(directory, 8192, 3, extra=100)
            got = []
            with Stream.replay(path, RATE, FRAME, realtime=False) as sky:
                sky.subscribe(lambda counter, x: got.append((counter, x)))
                sky.wait()
        self.assertEqual([c for c, _ in got], [8192, 8192 + FRAME, 8192 + 2 * FRAME])
        for k, (_, x) in enumerate(got):
            self.assertEqual((x.shape, x.dtype, x.flags.writeable), ((FRAME,), np.complex64, False))
            np.testing.assert_allclose(x, samples[k * FRAME:(k + 1) * FRAME], atol=1e-6)

    def test_begins_with_the_first_wait(self):
        """However long the hooks take to be subscribed, they get every frame,
        with realtime and without; a replay never waited for gives none, and
        its block still ends."""
        with tempfile.TemporaryDirectory() as directory:
            path, _ = recording(directory, 0, 3)
            for realtime in (False, True):
                got = []
                with Stream.replay(path, RATE, FRAME, realtime=realtime) as sky:
                    time.sleep(0.05)
                    sky.subscribe(lambda counter, x: got.append(counter))
                    time.sleep(0.05)
                    self.assertEqual(got, [])
                    sky.wait()
                self.assertEqual(got, [0, FRAME, 2 * FRAME])
            with Stream.replay(path, RATE, FRAME) as sky:
                pass
            self.assertEqual(sky.frames, 0)

    def test_name_without_counter(self):
        """A recording's name must carry its first frame's counter."""
        with self.assertRaises(ValueError):
            with Stream.replay("sky.cs16", RATE, FRAME):
                pass

    def test_pace(self):
        """With realtime, frame k comes k frames' time after the first."""
        with tempfile.TemporaryDirectory() as directory:
            path, _ = recording(directory, 0, 5)
            times = []
            with Stream.replay(path, RATE, FRAME) as sky:
                sky.subscribe(lambda counter, x: times.append(time.monotonic()))
                sky.wait()
        self.assertAlmostEqual(times[-1] - times[0], 4 * FRAME / RATE, delta=0.04)


class Hooks(unittest.TestCase):
    def test_error_comes_back(self):
        """A hook's error stops the stream and comes back from wait()."""
        def hook(counter, x):
            if counter >= FRAME:
                raise ValueError("a hook's error")
        with tempfile.TemporaryDirectory() as directory:
            path, _ = recording(directory, 0, 4)
            with self.assertRaises(ValueError):
                with Stream.replay(path, RATE, FRAME, realtime=False) as sky:
                    sky.subscribe(hook)
                    sky.wait()

    def test_unsubscribe_itself(self):
        """A hook that unsubscribes itself after two frames gets two; another
        hook gets them all; none is left subscribed."""
        first, other = [], []
        with tempfile.TemporaryDirectory() as directory:
            path, _ = recording(directory, 0, 5)
            with Stream.replay(path, RATE, FRAME, realtime=False) as sky:
                def hook(counter, x):
                    first.append(counter)
                    if len(first) == 2:
                        sky.unsubscribe(hook)
                sky.subscribe(hook)
                sky.subscribe(lambda counter, x: other.append(counter))
                sky.wait()
                self.assertEqual(len(sky.hooks), 1)
        self.assertEqual((len(first), len(other)), (2, 5))


class Live(unittest.TestCase):
    def test_frames_from_packets(self):
        """Packets from counter 300 on, one lost and a whole frame's worth
        missing: frames from counter 1024 on, consecutive, zeros where
        samples are missing, the packets lost counted, and the recording
        named by the first frame's counter and equal to the frames."""
        first, count = 300, 40
        counters = first + SETS * np.arange(count)
        lost = {9} | set(range(20, 24))                         # One packet, then a frame's worth.
        board = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        board.bind(("127.0.0.1", 0))
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        sock.bind(("127.0.0.1", 0))
        sock.connect(board.getsockname())

        def signal(n):
            return 0.5 * np.exp(2j * np.pi * n / 97)

        got, done = [], threading.Event()
        last = (counters[-1] + SETS) // FRAME * FRAME - FRAME   # The last frame the packets fill.

        def hook(counter, x):
            got.append((counter, np.array(x)))
            if counter == last:
                done.set()

        with tempfile.TemporaryDirectory() as directory:
            sky = Stream(FRAME, RATE, record=Recording(str(pathlib.Path(directory) / "sky")))
            sky.subscribe(hook)
            sky.threads.append(sky.start(sky.receive, sock, SETS))
            for k, counter in enumerate(counters):
                if k not in lost:
                    samples = signal(counter + np.arange(SETS)).reshape(SETS, 1)
                    board.sendto(header_of(SETS, int(counter), 1) + pack(samples, 1), sock.getsockname())
            sky.wait(done, seconds=5)
            sky.finish()
            saved = np.fromfile(sky.recording, "<i2").reshape(-1, 2)
            name = pathlib.Path(sky.recording).name
        sock.close()
        board.close()

        self.assertEqual(name, "sky-1024.cs16")
        self.assertEqual([c for c, _ in got], list(range(1024, last + 1, FRAME)))
        for counter, x in got:
            n = counter + np.arange(FRAME)
            want = signal(n).astype(np.complex64)
            packet = (n - first) // SETS
            want[np.isin(packet, list(lost))] = 0
            np.testing.assert_allclose(x, want, atol=1 / 2047)
        self.assertEqual(sky.lost, len(lost))
        frames = np.concatenate([x for _, x in got])
        np.testing.assert_array_equal(saved, np.round(np.stack([frames.real, frames.imag], axis=1)
                                                      * IQ_FULL_SCALE).astype("<i2")[:len(saved)])
        self.assertEqual(len(saved), len(frames))


class TwoChannels(unittest.TestCase):
    def test_live_hooks_and_recording(self):
        """Packets of RX1 and RX2: a hook of channel 1 gets RX1's frames, of
        channel 2 RX2's, of None both as (2, frame), all at one counter;
        the recording, named -rx12, replays as the same frames."""
        board = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        board.bind(("127.0.0.1", 0))
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        sock.bind(("127.0.0.1", 0))
        sock.connect(board.getsockname())
        sets, count = SETS // 2, 40                          # 5 frames.
        counters = 1024 + sets * np.arange(count)

        def signal(n, channel):
            return 0.5 * np.exp(2j * np.pi * n / (97 if channel == 1 else 31))

        got = {1: [], 2: [], None: [], STREAM_RAW: []}
        done = threading.Event()
        with tempfile.TemporaryDirectory() as directory:
            sky = Stream(FRAME, RATE, record=Recording(str(pathlib.Path(directory) / "sky")), channels=2)
            for channel in got:
                sky.subscribe(lambda counter, x, channel=channel: got[channel].append((counter, np.array(x))),
                              channel)
            sky.subscribe(lambda counter, x: done.set() if counter == 1024 + 4 * FRAME else None)
            sky.threads.append(sky.start(sky.receive, sock, sets))
            for counter in counters:
                n = counter + np.arange(sets)
                both = np.stack([signal(n, 1), signal(n, 2)], axis=1)
                board.sendto(header_of(sets, int(counter), 3) + pack(both, 3), sock.getsockname())
            sky.wait(done, seconds=5)
            sky.finish()
            path = pathlib.Path(sky.recording)
            replayed = []
            with Stream.replay(path, RATE, FRAME, realtime=False) as again:
                again.subscribe(lambda counter, x: replayed.append((counter, np.array(x))), None)
                again.wait()
        sock.close()
        board.close()

        self.assertEqual(path.name, "sky-1024-rx12.cs16")
        self.assertEqual([c for c, _ in got[1]], [1024 + k * FRAME for k in range(5)])
        for k, (counter, x) in enumerate(got[None]):
            n = counter + np.arange(FRAME)
            self.assertEqual(x.shape, (2, FRAME))
            np.testing.assert_allclose(x[0], signal(n, 1), atol=1 / 2047)
            np.testing.assert_allclose(x[1], signal(n, 2), atol=1 / 2047)
            np.testing.assert_array_equal(got[1][k][1], x[0])
            np.testing.assert_array_equal(got[2][k][1], x[1])
            raw = got[STREAM_RAW][k][1]                         # The int16 frame: each instant RX1, RX2, I and Q.
            self.assertEqual((raw.shape, raw.dtype), ((FRAME, 2, 2), np.int16))
            np.testing.assert_array_equal(raw[:, :, 0].T, np.rint(x.real * IQ_FULL_SCALE))
            np.testing.assert_array_equal(raw[:, :, 1].T, np.rint(x.imag * IQ_FULL_SCALE))
        self.assertEqual([c for c, _ in replayed], [c for c, _ in got[None]])
        for (_, a), (_, b) in zip(replayed, got[None]):
            np.testing.assert_allclose(a, b, atol=1e-6)

    def test_channel_refused(self):
        """A one-channel stream has no RX2."""
        with self.assertRaises(ValueError):
            Stream(FRAME, RATE).subscribe(lambda counter, x: None, 2)


class Recordings(unittest.TestCase):
    def test_opened_at_once_named_at_the_end(self):
        """A Recording's file is there, open and empty, the moment it is
        made, as PREFIX.part; finished, it is PREFIX-COUNTER.cs16, over one
        there already; a PREFIX ending in .cs16 loses it."""
        with tempfile.TemporaryDirectory() as directory:
            folder = pathlib.Path(directory)
            (folder / "sky-4096-rx12.cs16").write_bytes(b"an older one")
            recording = Recording(str(folder / "sky.cs16"))
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ["sky-4096-rx12.cs16", "sky.part"])
            recording.file.write(b"new")
            path = recording.finish(4096, 2)
            self.assertEqual((pathlib.Path(path).name, pathlib.Path(path).read_bytes()), ("sky-4096-rx12.cs16", b"new"))
            self.assertEqual([p.name for p in folder.iterdir()], ["sky-4096-rx12.cs16"])
            self.assertIsNone(Recording(str(folder / "none")).finish(None, 1))   # No frame: nothing left.
            self.assertEqual([p.name for p in folder.iterdir()], ["sky-4096-rx12.cs16"])

    def test_discarded_without_a_frame(self):
        """A recording given up before its first frame leaves nothing; one
        finished first is kept."""
        with tempfile.TemporaryDirectory() as directory:
            prefix = str(pathlib.Path(directory) / "sky")
            Recording(prefix).discard()
            self.assertEqual(os.listdir(directory), [])
            kept = Recording(prefix)
            path = kept.finish(4096, 1)
            kept.discard()
            self.assertEqual(os.listdir(directory), [os.path.basename(path)])

    def test_cannot_be_written(self):
        """A path that cannot be written fails as the Recording is made."""
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(OSError):
                Recording(str(pathlib.Path(directory) / "no-such-folder" / "sky"))


class Keeping(unittest.TestCase):
    def test_memory(self):
        """A Memory hook keeps the raw frames of a replay from its first on,
        until full, the rest counted as missed; frames() gives a view of
        those kept, and refuses others."""
        with tempfile.TemporaryDirectory() as directory:
            path, _ = recording(directory, 4096, 6)
            memory = Memory(FRAME, 1, 4)
            with Stream.replay(path, RATE, FRAME, realtime=False) as sky:
                sky.subscribe(memory, STREAM_RAW)
                sky.wait()
            pairs = np.fromfile(path, "<i2").reshape(-1, FRAME, 1, 2)
        self.assertEqual((memory.first, memory.kept, memory.missed), (4096, 4, 2))
        np.testing.assert_array_equal(memory.frames(4096 + FRAME, 2), pairs[1:3])
        with self.assertRaises(ValueError):
            memory.frames(4096 + 3 * FRAME, 2)


class Transmit(unittest.TestCase):
    def test_packets_for_their_counters(self):
        """Samples sent from a counter on arrive as packets of `sets` sample
        sets of TX1 and TX2, each for the counter of its first: TX1 the
        samples sent, TX2 zeros."""
        board = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        board.bind(("127.0.0.1", 0))
        board.settimeout(1)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        sock.connect(board.getsockname())
        sky = Stream(FRAME, RATE)
        sky.iq, sky.sets, sky.free = SimpleNamespace(socket=sock), SETS, 1 << 24
        sky.threads.append(sky.start(sky.sender))
        samples = (0.5 * np.exp(2j * np.pi * np.arange(4 * SETS) / 50)).astype(np.complex64)
        sky.transmit(samples, 40960)
        got = [parse(board.recv(65535)) for _ in range(4)]
        sky.finish()
        sock.close()
        board.close()
        self.assertEqual([c for c, _, _ in got], [40960, 40960 + SETS, 40960 + 2 * SETS, 40960 + 3 * SETS])
        self.assertEqual({mask for _, mask, _ in got}, {3})
        both = np.concatenate([x for _, _, x in got])
        np.testing.assert_allclose(both[:, 0], samples, atol=1 / 2047)
        np.testing.assert_array_equal(both[:, 1], 0)

    def test_refused(self):
        """No transmitter (a replay), or no room in the ring: refused."""
        sky = Stream(FRAME, RATE)
        with self.assertRaises(ValueError):
            sky.transmit(np.zeros(10, np.complex64), 0)
        sky.iq, sky.sets, sky.free = SimpleNamespace(socket=None), SETS, 100
        with self.assertRaises(ValueError):
            sky.transmit(np.zeros(SETS, np.complex64), 0)
        sky.free = 1 << 24
        with self.assertRaises(ValueError):                     # Not whole packets.
            sky.transmit(np.zeros(SETS + 1, np.complex64), 0)


if __name__ == "__main__":
    unittest.main()
