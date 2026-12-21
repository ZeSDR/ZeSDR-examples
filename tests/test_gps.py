#
# test_gps.py: the GPS example's three steps, without a board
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
# The codes are IS-GPS-200's: their first ten chips as its table gives
# them, balanced, and three-valued against one another, and laid out at
# the receiver's samples by the instant of each. One second of a synthetic
# sky, two satellites in noise with a Doppler between the bins, a slow
# drift and data bits: step 1 finds both and nothing else, step 2 locks
# onto both and follows their Doppler and code, step 3 makes both
# anew into a synthetic sky that step 1 reads the same. Noise alone passes
# for no satellite. Step 4 sends each satellite at its level and finds
# the chunks of a replayed recording on RX2; step 0 measures the loop's
# delay, or gives up on a pulse too weak; step 5 compares. The Receiver
# does not switch the transmitters on when told not to.

import math
import pathlib
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace

import numpy as np

from common.receive import Receiver
from common.stream import STREAM_RAW, Memory, Recording, Stream

# The example's modules import one another by name, as run.py does.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "examples" / "gps"))
import config                                                   # noqa: E402
import helpers                                                  # noqa: E402
from step0_loop_delay import LoopDelay                          # noqa: E402
from step1_acquisition import Acquisition                       # noqa: E402
from step2_tracking import Tracking                             # noqa: E402
from step2_tracking import Output                               # noqa: E402
from step3_replica import Replica                               # noqa: E402
from step4_transmit import Capture as Captured, Transmitter, load_sent, save_sent   # noqa: E402
from step5_compare import Comparison                            # noqa: E402

# IS-GPS-200 Table 3-Ia: the first 10 chips of each PRN's code, in octal,
# logic 1 as a 1 (the first chip the highest bit).
FIRST_CHIPS = {
    1: 0o1440, 2: 0o1620, 3: 0o1710, 4: 0o1744, 5: 0o1133, 6: 0o1455, 7: 0o1131, 8: 0o1454,
    9: 0o1626, 10: 0o1504, 11: 0o1642, 12: 0o1750, 13: 0o1764, 14: 0o1772, 15: 0o1775, 16: 0o1776,
    17: 0o1156, 18: 0o1467, 19: 0o1633, 20: 0o1715, 21: 0o1746, 22: 0o1763, 23: 0o1063, 24: 0o1706,
    25: 0o1743, 26: 0o1761, 27: 0o1770, 28: 0o1774, 29: 0o1127, 30: 0o1453, 31: 0o1625, 32: 0o1712,
}
SEED = 1575
# The synthetic satellites: PRN, Doppler (Hz) at the start, drift (Hz a
# second), code delay (chips), C/N0 (dB-Hz).
SATELLITES = ((5, -2337.0, 3.0, 211.3, 45.0), (17, 3125.0, -2.0, 870.6, 42.0))


def noise(count, rng):
    """Complex noise of unit power."""
    return (rng.normal(size=count) + 1j * rng.normal(size=count)) / np.sqrt(2)


class Satellite:
    """A satellite's signal at config.RATE over `count` samples: its
    carrier at `doppler` Hz drifting by `drift` Hz a second, its code
    `delay` chips late and its rate moved with the carrier, a data bit
    every 20 ms; amplitude for `cn0` dB-Hz in unit noise."""

    def __init__(self, prn, doppler, drift, delay, cn0, rng, count):
        t = np.arange(count) / config.RATE
        cycles = doppler * t + 0.5 * drift * t ** 2                 # The carrier's turns so far.
        self.code = (t * config.CHIP_RATE + cycles * config.CHIP_RATE / config.L1 - delay) % config.CODE_LENGTH
        self.bits = rng.choice([-1, 1], size=int(t[-1] / 0.02) + 2)[(t / 0.02 + 0.37).astype(int)]
        self.doppler = doppler + drift * t
        amplitude = np.sqrt(10 ** (cn0 / 10) / config.RATE)
        chips = helpers.ca_chips(prn)[np.floor(self.code).astype(np.int64)]
        self.signal = amplitude * self.bits * chips * np.exp(2j * np.pi * cycles + 1j)


class Codes(unittest.TestCase):
    def test_first_chips(self):
        """Each code's first 10 chips are the standard's."""
        for prn, octal in FIRST_CHIPS.items():
            logic = (1 - helpers.ca_chips(prn)[:10]) // 2
            self.assertEqual(int("".join(map(str, logic)), 2), octal, f"PRN {prn}")

    def test_balanced(self):
        """512 chips of -1 (logic 1) and 511 of +1 in each code."""
        for prn in config.PRNS:
            self.assertEqual(int(np.sum(helpers.ca_chips(prn) == -1)), 512, f"PRN {prn}")

    def test_cross_correlation(self):
        """Two different codes, at every shift, correlate to -65, -1 or 63
        only: Gold codes' three values."""
        codes = np.array([helpers.ca_chips(prn) for prn in config.PRNS], float)
        spectra = np.fft.fft(codes, axis=1)
        for a in range(len(codes)):
            for b in range(a + 1, len(codes)):
                corr = np.rint(np.fft.ifft(spectra[a] * np.conj(spectra[b])).real).astype(int)
                self.assertLessEqual(set(corr), {-65, -1, 63}, f"PRNs {a + 1} and {b + 1}")

    def test_code_at(self):
        """At the code's own rate from chip 0: FRAME samples, each the chip on
        the air at its instant; from a code phase on, the same shifted."""
        chips = helpers.ca_chips(7)
        code = helpers.code_at(chips, 0, config.CHIP_RATE, config.RATE, config.FRAME)
        self.assertEqual((code.shape, code.dtype), ((config.FRAME,), np.float32))
        for k in (0, 3, 4, 1000, 2047, 4095):
            self.assertEqual(code[k], chips[int(k / config.RATE * config.CHIP_RATE)])
        # From 1020.7 chips on, about 0.25 chips a sample: 1020.7,
        # 1020.95, 1021.2, ..., past 1022 back to chip 0.
        shifted = helpers.code_at(chips, 1020.7, config.CHIP_RATE, config.RATE, 12)
        self.assertEqual(list(shifted), [chips[k % 1023] for k in (1020, 1020, 1021, 1021, 1021, 1021,
                                                                     1022, 1022, 1022, 1022, 0, 0)])

    def test_a_row_each(self):
        """Codes and carriers made together, a row each, are those made one
        by one; a code phase or a phase of one number holds for every row."""
        prns, rng = (3, 17, 28), np.random.default_rng(SEED)
        chips = np.array([helpers.ca_chips(prn) for prn in prns])
        frequency, phase, start = rng.uniform(-4000, 4000, 3), rng.uniform(0, 6, 3), rng.uniform(0, 1023, 3)
        rate = config.CHIP_RATE * (1 + frequency / config.L1)
        codes = helpers.code_at(chips, start, rate, config.RATE, config.CHUNK)
        same = helpers.code_at(chips, 0, config.CHIP_RATE, config.RATE, config.FRAME)
        carriers = helpers.carrier(phase, frequency, config.RATE, config.CHUNK)
        zero = helpers.carrier(0, frequency, config.RATE, config.FRAME)
        for k in range(len(prns)):
            np.testing.assert_array_equal(codes[k], helpers.code_at(chips[k], start[k], rate[k], config.RATE,
                                                                    config.CHUNK))
            np.testing.assert_array_equal(same[k], helpers.code_at(chips[k], 0, config.CHIP_RATE, config.RATE,
                                                                   config.FRAME))
            np.testing.assert_array_equal(carriers[k], helpers.carrier(phase[k], frequency[k], config.RATE,
                                                                       config.CHUNK))
            np.testing.assert_array_equal(zero[k], helpers.carrier(0, frequency[k], config.RATE, config.FRAME))


SECONDS = 6.0                           # Seconds of synthetic sky: the search and the lock, on a slow runner too.
FIRST = 40 * config.FRAME               # The recording's first counter.
SCALE = 0.1                             # The sky's noise at 10 % of full scale, as the board's is near.


def replay_config(**changes):
    """config's numbers with `changes`, for a step that should run shorter."""
    numbers = {name: getattr(config, name) for name in dir(config) if name.isupper()}
    return SimpleNamespace(**{**numbers, **changes})


class Steps(unittest.TestCase):
    """A synthetic sky, recorded as a .cs16 file and replayed in real time
    through the three steps as run.py runs them."""

    @classmethod
    def setUpClass(cls):
        rng = np.random.default_rng(SEED)
        count = int(SECONDS * config.RATE) // config.FRAME * config.FRAME
        cls.satellites = {prn: Satellite(prn, *rest, rng, count) for prn, *rest in SATELLITES}
        sky = noise(count, rng)
        for satellite in cls.satellites.values():
            sky = sky + satellite.signal
        pairs = np.round(np.stack([sky.real, sky.imag], axis=1) * SCALE * 2047).astype("<i2")
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / f"sky-{FIRST}.cs16"
            path.write_bytes(pairs.tobytes())
            cls.acquisition = Acquisition(config)
            with Stream.replay(path, config.RATE, config.FRAME) as stream:
                cls.peaks, cls.counter, _ = cls.acquisition.run(stream)
                cls.hooks_after_step1 = list(stream.hooks)
                cls.tracking = Tracking(config)
                cls.outputs, cls.summaries, cls.next_counter = cls.tracking.run(stream, cls.peaks, cls.counter)
                cls.hooks_after_step2 = list(stream.hooks)
                stream.stop()
        cls.replica = Replica(config)
        cls.synthetic = cls.acquisition.search(cls.replica.synthetic_sky(cls.outputs))

    def test_step1_finds_both(self):
        """Both found in the 100 ms searched within half a Doppler step and a
        sample, and no other; the search began at a frame of the recording
        (whichever came once step 1 listened); its hook gone."""
        at = self.counter - FIRST                               # The first sample searched.
        self.assertEqual((at >= 0, at % config.FRAME), (True, 0))
        self.assertEqual([p.prn for p in self.peaks if p.present], sorted(self.satellites))
        for prn, satellite in self.satellites.items():
            peak = self.peaks[prn - 1]
            self.assertLessEqual(abs(peak.doppler - satellite.doppler[at:at + config.FRAMES * config.FRAME].mean()),
                                 config.DOPPLER_STEP / 2 + 5)
            delay = (-satellite.code[at]) % config.CODE_LENGTH
            self.assertLessEqual(abs(peak.code_phase - delay), config.CHIP_RATE / config.RATE + 0.5)
        self.assertEqual(self.hooks_after_step1, [])

    def test_step2_locks_and_hands_over(self):
        """Both locked, so tracking ended before LOCK_LIMIT; each one's FLL
        output, at the frame after the last tracked, within 2 Hz of the true
        Doppler and 0.1 chip of the true code phase; its C/N0 within 3 dB
        (a data bit's change inside a millisecond pulls the estimate down)
        and its amplitude within 1.5 dB; its hook gone."""
        self.assertTrue(all(s.locked for s in self.summaries))
        self.assertLess(self.tracking.ms, config.LOCK_LIMIT)
        self.assertEqual(sorted(o.prn for o in self.outputs), sorted(self.satellites))
        at = self.next_counter - FIRST                          # The sample the FLL output is at.
        for o in self.outputs:
            satellite = self.satellites[o.prn]
            self.assertLess(abs(o.frequency - satellite.doppler[at]), 2, f"G{o.prn}")
            error = (o.code_phase - satellite.code[at] + config.CODE_LENGTH / 2) % config.CODE_LENGTH
            self.assertLess(abs(error - config.CODE_LENGTH / 2), 0.1, f"G{o.prn}")
        for s in self.summaries:
            self.assertLess(abs(s.cn0 - dict((x[0], x[4]) for x in SATELLITES)[s.prn]), 3, f"G{s.prn}")
        for o in self.outputs:                                  # The amplitude, in full scale, within 1.5 dB.
            cn0 = dict((x[0], x[4]) for x in SATELLITES)[o.prn]
            true = np.sqrt(10 ** (cn0 / 10) / config.RATE) * SCALE
            self.assertLess(abs(20 * np.log10(o.amplitude / true)), 1.5, f"G{o.prn}: {o.amplitude} vs {true}")
        self.assertEqual(self.hooks_after_step2, [])

    def test_step3_finds_them_where_the_fll_puts_them(self):
        """The 40 ms made from the FLL output: step 1 finds both where the FLL
        output puts them, and no other."""
        self.assertEqual([p.prn for p in self.synthetic if p.present], sorted(self.satellites))
        self.assertTrue(self.replica.compare(self.synthetic, self.outputs))

    def test_code_phase_at_the_end_of_a_code(self):
        """A satellite whose code phase starts a frame just short of 1023,
        at the highest Doppler, the last of the table's rows: its early,
        prompt and late codes stay its own, within its three copies."""
        tracking = Tracking(config)
        peaks = [self.peaks[prn - 1]._replace(doppler=float(config.DOPPLER_MAX)) for prn in sorted(self.satellites)]
        tracking.begin(peaks, 0, endless=True)
        frame = np.zeros(config.FRAME, np.complex64)
        tracking.on_frame(0, frame)                             # The latch.
        tracking.code_phase[:] = config.CODE_LENGTH - 1e-3
        tracking.on_frame(config.FRAME, frame)

    def test_a_frame_of_zeros_does_not_move_the_frequency(self):
        """Lost packets leave zeros: a prompt of exactly 0 has no angle, so
        the frequency loop stays where it is, whatever the prompt before or
        after it; a data bit's flip does not move it either."""
        tracking = Tracking(config)
        peak = self.peaks[SATELLITES[0][0] - 1]._replace(doppler=1000.0, sample=0)
        chips = helpers.ca_chips(peak.prn)
        n, zeros = config.FRAME, np.zeros(config.FRAME, np.complex64)
        code_rate = config.CHIP_RATE * (1 + peak.doppler / config.L1)
        for turn in np.exp(1j * np.pi * np.array([0.25, 0.75, 1.25, 1.75])):    # A prompt in each quadrant.
            tracking.begin([peak], 0, endless=True)
            for k, sign in enumerate((1, 0, 1, -1, 0, -1)):
                code_phase = k * n * code_rate / config.RATE
                frame = sign * turn * helpers.carrier(2 * np.pi * peak.doppler * k * n / config.RATE, peak.doppler,
                                                      config.RATE, n) \
                    * helpers.code_at(chips, code_phase, code_rate, config.RATE, n)
                tracking.on_frame(k * n, frame.astype(np.complex64) if sign else zeros)
            self.assertAlmostEqual(float(tracking.frequency[0]), peak.doppler, delta=0.01)

    def test_bits(self):
        """The 40 ms hold one data bit of each value: with the carrier and the
        code wiped off again, each millisecond is +amplitude for 20 ms, then
        -amplitude for 20 ms."""
        o, count = self.outputs[0], 2 * config.BIT * config.FRAME
        wiped = (self.replica.synthetic_sky([o]) * np.conj(helpers.carrier(o.phase, o.frequency, config.RATE, count))
                 * helpers.code_at(helpers.ca_chips(o.prn), o.code_phase, o.code_rate, config.RATE, count))
        bits = wiped.reshape(2 * config.BIT, config.FRAME).mean(axis=1) / o.amplitude
        np.testing.assert_allclose(bits, [1] * config.BIT + [-1] * config.BIT, atol=1e-3)


class Transmission(unittest.TestCase):
    """Step 4's chunks, from a made-up FLL output of 12 satellites, and its
    schedule against a replayed sky."""

    COUNTER = 409600                    # The FLL output's counter.

    def outputs(self):
        rng = np.random.default_rng(SEED)
        made = [Output(prn, rng.uniform(-4000, 4000), 0.0, rng.uniform(0, 2 * math.pi), rng.uniform(0, 1023),
                       rng.uniform(5e-4, 2e-3)) for prn in range(1, 13)]
        return [o._replace(code_rate=config.CHIP_RATE * (1 + o.frequency / config.L1)) for o in made]

    def continuous(self, outputs, start, count, bits):
        """Every satellite carried to `start` and built with one exp over all
        `count` samples: the reference without frames or chunks."""
        t = (start - self.COUNTER) / config.RATE
        total = np.zeros(count, complex)
        for o in outputs:
            phase, code_phase = o.phase + 2 * math.pi * o.frequency * t, o.code_phase + o.code_rate * t
            total += (o.amplitude * bits * np.exp(1j * (phase + 2 * math.pi * o.frequency * np.arange(count) / config.RATE))
                      * helpers.code_at(helpers.ca_chips(o.prn), code_phase, o.code_rate, config.RATE, count))
        return total

    def test_seamless(self):
        """Two chunks one after the other equal one continuous build of their
        80 ms: no step in the carrier or the code, inside a chunk or at the
        join; the bits +1, -1, +1, -1, 20 ms each."""
        outputs, tx = self.outputs(), Transmitter(config)
        tx.begin(outputs, self.COUNTER)
        start, length = self.COUNTER + 30 * config.FRAME, 2 * config.BIT * config.FRAME
        joined = np.concatenate([tx.chunk(start), tx.chunk(start + length)])
        bits = np.tile(np.repeat([1.0, -1.0], config.BIT * config.FRAME), 2)
        reference = self.continuous(outputs, start, 2 * length, bits) * config.TX_SCALE
        self.assertLess(np.abs(joined - reference).max(), 1e-4 * np.abs(reference).max())

    def test_level_and_clipping(self):
        """Each satellite goes out at its amplitude times TX_SCALE, however
        many there are; a sky that would clip is refused."""
        one = self.outputs()[:1]
        tx = Transmitter(config)
        tx.begin(one, self.COUNTER)
        chunk = tx.chunk(self.COUNTER)
        self.assertAlmostEqual(np.abs(chunk).max() / (one[0].amplitude * config.TX_SCALE), 1, delta=1e-3)
        tx.begin([o._replace(amplitude=1.5 / config.TX_SCALE) for o in self.outputs()], self.COUNTER)
        with self.assertRaisesRegex(ValueError, "TX_SCALE"):
            tx.chunk(self.COUNTER)

    def test_early(self):
        """A chunk sent `early` samples early is the sky from that much
        after its start: one continuous build from there, a fraction of a
        sample included; and the next chunk joins on."""
        outputs, tx = self.outputs(), Transmitter(config)
        early = 37.97
        tx.begin(outputs, self.COUNTER, early)
        start, length = self.COUNTER + 30 * config.FRAME, 2 * config.BIT * config.FRAME
        joined = np.concatenate([tx.chunk(start), tx.chunk(start + length)])
        bits = np.tile(np.repeat([1.0, -1.0], config.BIT * config.FRAME), 2)
        reference = self.continuous(outputs, start + early, 2 * length, bits) * config.TX_SCALE
        self.assertLess(np.abs(joined - reference).max(), 1e-4 * np.abs(reference).max())

    def test_as_step3(self):
        """A chunk is step 3's synthetic sky carried to the chunk's start."""
        outputs, tx = self.outputs(), Transmitter(config)
        tx.begin(outputs, self.COUNTER)
        start = self.COUNTER + 7 * config.FRAME
        chunk = tx.chunk(start)
        t = (start - self.COUNTER) / config.RATE
        carried = [o._replace(phase=o.phase + 2 * math.pi * o.frequency * t, code_phase=o.code_phase + o.code_rate * t)
                   for o in outputs]
        step3 = Replica(config).synthetic_sky(carried) * config.TX_SCALE
        self.assertLess(np.abs(chunk - step3).max(), 1e-4 * np.abs(step3).max())

    def test_fast(self):
        """A chunk of 12 satellites is made well within the 40 ms it plays."""
        tx = Transmitter(config)
        tx.begin(self.outputs(), self.COUNTER)
        length = 2 * config.BIT * config.FRAME
        tx.chunk(self.COUNTER)
        began = time.perf_counter()
        for k in range(1, 6):
            tx.chunk(self.COUNTER + k * length)
        self.assertLess((time.perf_counter() - began) / 5, 0.04)

    def test_schedule_and_capture(self):
        """Against a replayed sky of RX1 and RX2: the chunks start at frames'
        counters, the first TX_BEFORE ms into the capture, then back to
        back, SECONDS of them; each is sent when the latest frame is
        TX_MARGIN before its start (within a frame or two of the replay's
        timing); the capture holds both channels' frames as the recording
        does, TX_AFTER ms past the last chunk; the hook gone at the end."""
        short, seconds = replay_config(TX_BEFORE=50, TX_AFTER=50), 1
        frames = short.TX_BEFORE + 1000 + short.TX_AFTER
        rng = np.random.default_rng(1)
        pairs = rng.integers(-300, 301, size=((frames + 150) * config.FRAME, 2, 2)).astype("<i2")
        sent, latest = [], [None]
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / f"sky-{FIRST}-rx12.cs16"
            path.write_bytes(pairs.tobytes())
            memory = Memory(config.FRAME, 2, frames + 150)
            with Stream.replay(path, config.RATE, config.FRAME) as stream:
                stream.subscribe(memory, STREAM_RAW)            # First, as run.py does.
                stream.subscribe(lambda counter, x: latest.__setitem__(0, counter))
                stream.transmit = lambda samples, start: sent.append((start, latest[0], len(samples)))
                capture = Transmitter(short).run(stream, memory, self.outputs()[:2], FIRST, seconds)
                stream.unsubscribe(memory)
                hooks = list(stream.hooks)
            stored = memory.save(Recording(str(pathlib.Path(directory) / "kept")))
            self.assertEqual(memory.save(Recording(str(pathlib.Path(directory) / "kept"))), stored)   # Over it.
            saved = np.fromfile(stored, "<i2").reshape(-1, 2, 2)
        length, margin, frame = 2 * config.BIT * config.FRAME, config.TX_MARGIN * config.FRAME, config.FRAME
        starts = [start for start, _, _ in sent]
        self.assertEqual(len(sent), 1000 // (2 * config.BIT))
        self.assertEqual(starts[0], capture.first + short.TX_BEFORE * frame)
        self.assertEqual((capture.start, capture.length, capture.chunks), (starts[0], 1000, len(sent)))
        self.assertTrue(all(start % frame == 0 for start in starts))
        self.assertEqual(np.diff(starts).tolist(), [length] * (len(starts) - 1))
        self.assertTrue(all(size == length for _, _, size in sent))
        for start, at, _ in sent[1:]:
            lead = start - at - frame
            self.assertLessEqual(lead, margin)
            self.assertGreaterEqual(lead, margin - 3 * frame)
        self.assertEqual(capture.frames.shape, (frames, frame, 2, 2))
        k = (capture.first - FIRST) // frame
        np.testing.assert_array_equal(capture.frames.reshape(-1, 2, 2), pairs[k * frame:(k + frames) * frame])
        m = (memory.first - FIRST) // frame                     # Memory kept from its first frame on.
        self.assertEqual(pathlib.Path(stored).name, f"kept-{memory.first}-rx12.cs16")
        np.testing.assert_array_equal(saved, pairs[m * frame:(m + memory.kept) * frame])
        self.assertEqual(capture.first + frames * frame, starts[-1] + length + short.TX_AFTER * frame)
        self.assertEqual(len(hooks), 1)                          # Only the test's own hook is left.


class Bench:
    """A stand-in for the stream on the bench: RX2 hears what transmit()
    sends DELAY samples late, turned by a carrier phase, with a DC offset,
    an I/Q image and noise; one frame of nothing first."""

    DELAY, FIRST = 37.31, 400 * config.FRAME

    def __init__(self):
        self.hook, self.rng = None, np.random.default_rng(SEED)

    def subscribe(self, hook, channel=1):
        self.hook = hook
        hook(self.FIRST, np.zeros(config.FRAME, np.complex64))

    def unsubscribe(self, hook):
        self.hook = None

    def wait(self, event):
        if not event.wait(5):
            raise AssertionError("the bench's event never came")

    def transmit(self, samples, start):
        n = config.FRAME
        padded = np.concatenate([samples, np.zeros(n, complex)])
        f = np.fft.fftfreq(len(padded))
        late = np.fft.ifft(np.fft.fft(padded) * np.exp(-2j * np.pi * f * self.DELAY))[:len(samples)]
        late = 0.02 * np.exp(1.1j) * late
        late = late + 0.05 * np.conj(late) + 0.004
        late = late + 0.0026 * noise(len(late), self.rng)
        for k in range(len(samples) // n):
            self.hook(start + k * n, late[k * n:(k + 1) * n].astype(np.complex64))


class Looping(unittest.TestCase):
    """Step 0: its pulse, and its delay on a stand-in bench."""

    def test_pulse(self):
        """A frame long, its peak at the middle, nothing at its ends, its
        band above DC, from half a width to one and a half."""
        pulse = LoopDelay(config).pulse
        n = config.FRAME
        self.assertEqual(pulse.shape, (n,))
        self.assertEqual(int(np.argmax(np.abs(pulse))), n // 2)
        self.assertAlmostEqual(float(np.abs(pulse).max()), config.LOOP_LEVEL, places=5)
        self.assertLess(float(np.abs(pulse[[0, -1]]).max()), 1e-6)
        power = np.abs(np.fft.fft(pulse)) ** 2
        f = np.fft.fftfreq(n, 1 / config.RATE)
        band = f[power > 0.1 * power.max()]
        width = config.RATE / config.LOOP_SPACING
        self.assertGreater(band.min(), 0.4 * width)
        self.assertLess(band.max(), 1.6 * width)

    def test_delay_on_the_bench(self):
        """The delay found within three standard errors of the bench's, and
        those small: the image, the DC and the carrier's phase do not pull
        it."""
        delay = LoopDelay(config).run(Bench())
        self.assertEqual(delay.pulses, config.LOOP_PULSES)
        self.assertLess(delay.error, 0.06)
        self.assertLess(abs(delay.samples - Bench.DELAY), 3 * delay.error + 0.01)

    def test_nothing_heard(self):
        """No pulse on RX2: None."""
        received = 0.0026 * noise(config.LOOP_PULSES * 2 * config.FRAME, np.random.default_rng(5))
        self.assertIsNone(LoopDelay(config).estimate(received.reshape(config.LOOP_PULSES, -1)))

    def test_too_weak(self):
        """A pulse clear in the sum of all but in no batch of them: None."""
        loop, n = LoopDelay(config), config.FRAME
        received = 0.02 * noise(config.LOOP_PULSES * 2 * n, np.random.default_rng(6)).reshape(config.LOOP_PULSES, -1)
        received[:, 38:38 + n] += 0.03 * loop.pulse
        self.assertGreater(loop.delay_of(received.sum(axis=0))[1], config.LOOP_CLEAR)
        self.assertIsNone(loop.estimate(received))


class Comparing(unittest.TestCase):
    """Step 5 on a made-up capture: RX1 two satellites in noise; RX2 step
    4's own chunks of them, sent EARLY samples early and heard DELAY
    samples late, in noise, and noise alone before the first chunk and
    after the last."""

    DELAY = 7.3                         # Samples from TX1 to RX2, made up.
    EARLY = 5.0                         # Samples step 4 sent early: 2.3 left over.
    COUNTER = 409600                    # The FLL output's counter.

    @classmethod
    def setUpClass(cls):
        c = cls.config = replay_config(TX_BEFORE=100, TX_AFTER=100, SECOND=500)
        seconds = 2
        n, rng = c.FRAME, np.random.default_rng(SEED)
        frames = c.TX_BEFORE + seconds * 1000 + c.TX_AFTER
        first = cls.COUNTER + 50 * n
        start = first + c.TX_BEFORE * n
        count = frames * n

        # RX1: the real sky, the satellites moving on.
        rx1 = noise(count, rng) * 0.05
        for prn, doppler, drift, delay, cn0 in SATELLITES:
            rx1 = rx1 + 0.05 * Satellite(prn, doppler, drift, delay, cn0, rng, count).signal

        # RX2: what step 4 sends, from what step 2 would hand on, DELAY late.
        cls.outputs = [Output(prn, doppler + 0.4, config.CHIP_RATE * (1 + (doppler + 0.4) / config.L1),
                              rng.uniform(0, 2 * math.pi), rng.uniform(0, config.CODE_LENGTH), 1e-3)
                       for prn, doppler, *_ in SATELLITES]
        tx = Transmitter(c)
        tx.begin(cls.outputs, cls.COUNTER, cls.EARLY)
        chunks = seconds * 1000 // (2 * c.BIT)
        signal = np.concatenate([tx.chunk(start + k * 2 * c.BIT * n) for k in range(chunks)])
        padded = np.zeros(count + 64, complex)
        padded[c.TX_BEFORE * n:c.TX_BEFORE * n + len(signal)] = signal
        frequencies = np.fft.fftfreq(len(padded))
        late = np.fft.ifft(np.fft.fft(padded) * np.exp(-2j * np.pi * frequencies * cls.DELAY))[:count]
        peak = max(np.abs(signal.real).max(), np.abs(signal.imag).max())
        rx2 = late * 0.05 / peak + noise(count, rng) * 0.05    # Each satellite about 45 dB-Hz.

        both = np.stack([rx1, rx2], axis=-1).reshape(frames, n, 2)          # Each instant RX1, RX2.
        pairs = np.rint(np.stack([both.real, both.imag], axis=-1) * 2047).astype(np.int16)
        cls.pairs, cls.first, cls.start = pairs, first, start
        cls.capture = Captured(first, pairs, start, seconds * 1000, chunks, cls.outputs, cls.COUNTER, cls.EARLY)
        cls.regions, cls.compared = Comparison(c, Acquisition(c), Tracking(c)).run(cls.capture)

    def test_only_while_sent(self):
        """Step 1 finds the satellites on RX2 in the chunks' first 100 ms,
        none before the first chunk or after the last."""
        self.assertEqual([r.found for r in self.regions], [[], [5, 17], []])

    def test_delay_and_doppler(self):
        """Each satellite on RX2: DELAY less EARLY late, within 0.2 samples,
        every half second; the Doppler within 1 Hz of what was sent."""
        self.assertEqual(sorted(x.prn for x in self.compared), [5, 17])
        for x in self.compared:
            self.assertLess(np.abs(x.delays - (self.DELAY - self.EARLY)).max(), 0.2, f"G{x.prn}: {x.delays}")
            self.assertLess(abs(x.doppler - x.sent), 1, f"G{x.prn}")
            self.assertIsNotNone(x.real)
            self.assertIsNotNone(x.level)                       # RX2's strength against RX1, in dB

    def test_bits_at_the_chunks(self):
        """RX2's prompts turn over at the chunks' 20 ms bit edges, and nowhere
        else."""
        for x in self.compared:
            self.assertEqual(x.bit_at, 0, f"G{x.prn}")
            self.assertGreaterEqual(x.bits_there, x.edges - 1, f"G{x.prn}")
            self.assertLessEqual(x.bits_elsewhere, 2, f"G{x.prn}")


class Finding(unittest.TestCase):
    """Step 4 replayed: the chunks found on RX2 of a recording by its level,
    step 0's pulses before them left out."""

    @classmethod
    def setUpClass(cls):
        if not hasattr(Comparing, "pairs"):                     # Comparing's capture, made when run alone.
            Comparing.setUpClass()

    @staticmethod
    def find(pairs, first, sent=None):
        """Transmitter.find() on a Memory that kept `pairs` (frames, FRAME,
        2, 2) from the counter `first` on, the replay at its end."""
        memory = Memory(config.FRAME, 2, len(pairs))
        for k, frame in enumerate(pairs):
            memory(first + k * config.FRAME, frame)
        return Transmitter(Comparing.config).find(SimpleNamespace(wait=lambda: None), memory, [], 0, sent)

    def test_what_was_sent(self):
        """What was sent, written beside a recording and read back, gives
        the capture as the run had it, chunks and FLL output included."""
        with tempfile.TemporaryDirectory() as directory:
            recording = pathlib.Path(directory) / f"bench-{Comparing.first}-rx12.cs16"
            path = save_sent(Comparing.capture, recording)
            self.assertEqual(path, str(recording.with_suffix(".json")))
            sent = load_sent(recording)
            self.assertIsNone(load_sent(pathlib.Path(directory) / "other-0-rx12.cs16"))
        capture = self.find(Comparing.pairs, Comparing.first, sent)
        fields = ("first", "start", "length", "chunks", "counter", "early")
        self.assertEqual([getattr(capture, f) for f in fields], [getattr(Comparing.capture, f) for f in fields])
        np.testing.assert_array_equal(capture.frames, Comparing.pairs)
        self.assertEqual([tuple(o) for o in capture.outputs], [tuple(o) for o in Comparing.outputs])

    def test_chunks_found(self):
        """Comparing's capture behind 600 frames of noise, with step 0's
        pulses, every other frame loud: found whole, where it was made."""
        n, rng = config.FRAME, np.random.default_rng(7)
        lead = np.rint(rng.normal(scale=0.05 * 2047 / np.sqrt(2), size=(600, n, 2, 2))).astype(np.int16)
        lead[100:300:2, :, 1] *= 4
        capture = self.find(np.concatenate([lead, Comparing.pairs]), Comparing.first - len(lead) * n)
        self.assertEqual((capture.first, capture.start, capture.length, capture.chunks),
                         (Comparing.first, Comparing.start, 2000, 0))
        np.testing.assert_array_equal(capture.frames, Comparing.pairs)

    def test_nothing_found(self):
        """RX2 noise alone: None."""
        pairs = np.rint(np.random.default_rng(8).normal(scale=100, size=(1500, config.FRAME, 2, 2)))
        self.assertIsNone(self.find(pairs.astype(np.int16), 0))


class NotLocked(unittest.TestCase):
    def test_left_out(self):
        """A satellite that is not there never locks: tracking ends at
        LOCK_LIMIT, reports it not locked, hands no FLL output on for it,
        and lets go of the stream."""
        rng = np.random.default_rng(SEED)
        count = 900 * config.FRAME
        sky = noise(count, rng)
        pairs = np.round(np.stack([sky.real, sky.imag], axis=1) * SCALE * 2047).astype("<i2")
        short = replay_config(LOCK_LIMIT=700)                  # Past SETTLED + LOCK_WINDOW: judged, not locked.
        absent = Acquisition(config).find_peak(9, np.ones((len(np.arange(config.DOPPLER_MIN, config.DOPPLER_MAX + 1,
                                                                                config.DOPPLER_STEP)), config.FRAME)), 1)
        absent = absent._replace(present=True, doppler=1250.0, sample=1000)
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "sky-0.cs16"
            path.write_bytes(pairs.tobytes())
            tracking = Tracking(short)
            with Stream.replay(path, config.RATE, config.FRAME) as stream:
                outputs, summaries, _ = tracking.run(stream, [absent], 0)
                hooks = list(stream.hooks)
                stream.stop()
        self.assertEqual(tracking.ms, short.LOCK_LIMIT)
        self.assertEqual((len(summaries), summaries[0].locked, outputs, hooks), (1, False, [], []))


class NoiseAlone(unittest.TestCase):
    def test_nothing_found(self):
        """Noise passes for no satellite."""
        peaks = Acquisition(config).search(noise(config.FRAMES * config.FRAME, np.random.default_rng(SEED)).astype(np.complex64))
        self.assertEqual([p.prn for p in peaks if p.present], [])
        self.assertLess(max(p.metric for p in peaks), 1.5)


class Receiving(unittest.TestCase):
    def test_no_transmit(self):
        """transmit=False: receive switched on, transmit never."""
        calls = []
        rx = Receiver(SimpleNamespace(), 485, mask=1, transmit=False)
        rx.iq = SimpleNamespace(__enter__=lambda: None, radio=SimpleNamespace(rx=SimpleNamespace(rate=config.RATE)),
                                stream_tx=lambda on: calls.append(("tx", on)),
                                stream_rx=lambda mask, sets: calls.append(("rx", mask)))
        rx.iq.__enter__ = lambda: None
        Receiver.__enter__(rx)
        self.assertEqual(calls, [("rx", 1)])


if __name__ == "__main__":
    unittest.main()
