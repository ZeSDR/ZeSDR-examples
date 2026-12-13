#!/usr/bin/env python3
#
# run.py: a GPS receiver's first three steps, on the sky as it comes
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
# An active GPS antenna that sees the sky feeds RX1; nothing is transmitted.
#
#     python3 examples/gps/run.py --board zesdr-XXXX.local [--record recordings/sky]
#     python3 examples/gps/run.py --replay recordings/sky-COUNTER.cs16
#
# The sky comes as a stream of 1 ms frames, received all the time by a
# thread of its own (common/stream.py), or replayed from a recording at the
# same pace. Each step listens to it with a hook while it needs samples,
# and lets go when it is done. Every number is in config.py, the GPS
# building blocks in helpers.py, each step in a file of its own.

import argparse
import threading
from contextlib import contextmanager

import config
from step1_acquisition import Acquisition
from step2_tracking import Tracking
from step3_replica import Replica

import helpers
from common.levels import TX_GAIN_MIN
from common.radio import open_radio
from common.run import run
from common.stream import Ended, Stream


@contextmanager
def sky(args):
    """The sky as a stream of 1 ms frames: replayed from --replay, or live
    from RX1 at L1 with nothing transmitted; recorded under --record."""
    if args.replay:
        with Stream.replay(args.replay, config.RATE, config.FRAME, record=args.record) as stream:
            yield stream
        return
    with open_radio(args.board, config.L1, config.RATE, config.MTU) as radio:
        radio.tx.gain = TX_GAIN_MIN                     # The transmitter as quiet as it goes.
        radio.rx.gain = args.gain
        with Stream.live(radio, config.FRAME, config.SETS, record=args.record) as stream:
            yield stream


def main():
    parser = argparse.ArgumentParser(description="A GPS receiver's first three steps, on the sky as it comes")
    parser.add_argument("--board", help="the board's address (default: the board this runs on)")
    parser.add_argument("--gain", type=int, default=config.GAIN,
                        help=f"the receiver's gain in dB (default: {config.GAIN})")
    parser.add_argument("--record", metavar="PREFIX", help="the sky recorded to PREFIX-COUNTER.cs16")
    parser.add_argument("--replay", metavar="FILE", help="a recording replayed in place of the board")
    parser.add_argument("--seconds", type=float, help="stop after this many seconds of sky")
    args = parser.parse_args()

    with sky(args) as stream:
        if args.seconds:
            timer = threading.Timer(args.seconds, stream.stop)
            timer.daemon = True                         # It must not keep the program alive.
            timer.start()
        try:
            # Step 1, acquisition (step1_acquisition.py).
            # Intention: find which satellites are there, by brute force over every
            #            code, Doppler and code phase, in 100 ms of sky.
            # Outcome:   each one's code phase and Doppler, coarse: a quarter chip, 250 Hz.
            print("Step 1, acquisition: which satellites are there?")
            acquisition = Acquisition(config)
            peaks, counter, samples = acquisition.run(stream)
            rms, peak = helpers.levels(samples)
            print(f"the sky from counter {counter}: noise {100 * rms:.1f} % of full scale rms, peak {100 * peak:.0f} %"
                  f"{', CLIPPED: lower --gain' if peak >= config.CLIPPED else ''}")
            acquisition.report(peaks)

            # Step 2, tracking (step2_tracking.py).
            # Intention: lock onto each satellite and follow its code and carrier,
            #            frame by frame, until all are locked.
            # Outcome:   each one's FLL output: its Doppler to about a Hz, its code
            #            phase, its C/N0.
            print("\nStep 2, tracking: each one followed, frame by frame, until all are locked")
            tracking = Tracking(config)
            outputs, summaries, counter = tracking.run(stream, peaks, counter)
            tracking.report(summaries)

            # Step 3, re-creation (step3_replica.py).
            # Intention: prove the FLL output: make each locked satellite anew from
            #            it alone, 40 ms of a data bit 0 and a data bit 1.
            # Outcome:   step 1 finds each one where its FLL output puts it.
            print("\nStep 3, re-creation: each locked one made anew from its FLL output, searched by step 1")
            replica = Replica(config)
            replica.compare(acquisition.search(replica.synthetic_sky(outputs)), outputs)
        except Ended:
            print("\nthe sky ended before the three steps were done")
        assert not stream.hooks, "a step left its hook behind"
        stream.stop()
    print(f"\nthe stream: {stream.report()}")


if __name__ == "__main__":
    run(main)
