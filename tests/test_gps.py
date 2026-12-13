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
# for no satellite. The Receiver does not switch the transmitters on when
# told not to.

import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace

import numpy as np

from common.receive import Receiver
from common.stream import Stream

# The example's modules import one another by name, as run.py does.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "examples" / "gps"))
import config                                                   # noqa: E402
import helpers                                                  # noqa: E402
from step1_acquisition import Acquisition                       # noqa: E402
from step2_tracking import Tracking                             # noqa: E402
from step3_replica import Replica                               # noqa: E402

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
        the air at its instant; at a code phase and offset, the same shifted."""
        chips = helpers.ca_chips(7)
        code = helpers.code_at(chips, 0, config.CHIP_RATE, config.RATE, config.FRAME)
        self.assertEqual((code.shape, code.dtype), ((config.FRAME,), np.float32))
        for k in (0, 3, 4, 1000, 2047, 4095):
            self.assertEqual(code[k], chips[int(k / config.RATE * config.CHIP_RATE)])
        # From 1020.2 + 0.5 chips on, about 0.25 chips a sample: 1020.7,
        # 1020.95, 1021.2, ..., past 1022 back to chip 0.
        shifted = helpers.code_at(chips, 1020.2, config.CHIP_RATE, config.RATE, 12, offset=0.5)
        self.assertEqual(list(shifted), [chips[k % 1023] for k in (1020, 1020, 1021, 1021, 1021, 1021,
                                                                     1022, 1022, 1022, 1022, 0, 0)])


SECONDS = 2.5                           # Seconds of synthetic sky: enough for the search and the lock.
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
        (judged over 100 ms only, where a data bit's change inside a
        millisecond pulls the estimate down); its hook gone."""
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
        self.assertEqual(self.hooks_after_step2, [])

    def test_step3_finds_them_where_the_fll_puts_them(self):
        """The 40 ms made from the FLL output: step 1 finds both where the FLL
        output puts them, and no other."""
        self.assertEqual([p.prn for p in self.synthetic if p.present], sorted(self.satellites))
        self.assertTrue(self.replica.compare(self.synthetic, self.outputs))

    def test_bits(self):
        """The 40 ms hold one data bit of each value: with the carrier and the
        code wiped off again, each millisecond is +amplitude for 20 ms, then
        -amplitude for 20 ms."""
        o, count = self.outputs[0], 2 * config.BIT * config.FRAME
        wiped = (self.replica.synthetic_sky([o]) * np.conj(helpers.carrier(o.phase, o.frequency, config.RATE, count))
                 * helpers.code_at(helpers.ca_chips(o.prn), o.code_phase, o.code_rate, config.RATE, count))
        bits = wiped.reshape(2 * config.BIT, config.FRAME).mean(axis=1) / o.amplitude
        np.testing.assert_allclose(bits, [1] * config.BIT + [-1] * config.BIT, atol=1e-3)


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
