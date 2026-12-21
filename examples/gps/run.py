#!/usr/bin/env python3
#
# run.py: a GPS receiver's first three steps on the sky as it comes; with --transmit, two more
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
# An active GPS antenna that sees the sky feeds RX1; nothing is transmitted
# unless --transmit is given.
#
#     python3 examples/gps/run.py --board zesdr-XXXX.local [--record recordings/sky]
#     python3 examples/gps/run.py --replay recordings/sky-COUNTER.cs16
#     python3 examples/gps/run.py --board zesdr-XXXX.local --transmit 20
#     python3 examples/gps/run.py --replay recordings/sky-COUNTER-rx12.cs16 --transmit 20
#
# --transmit adds steps 0, 4 and 5, on the bench of README.md: first the
# delay from TX1 to RX2, by sinc pulses; then the satellites made anew go
# out on TX1 for SECONDS, that much early, while RX1 and RX2 are captured;
# then, with the board let go, RX2 (TX1 heard back) is compared with what
# was sent and with RX1. TX1 goes by cable, through an attenuator, to RX2
# alone, never to an antenna: a GPS signal on L1 would jam or fool every
# receiver near. TX2 is terminated in 50 ohms and sends zeros. Recorded,
# what was sent is written beside the recording. Replayed (a recording of
# RX1 and RX2), nothing is sent: step 4 finds the chunks on RX2, and step 5
# compares RX2 with what was sent, read back, and with RX1.
#
# The sky comes as a stream of 1 ms frames, received all the time by a
# thread of its own (common/stream.py), or replayed from a recording at the
# same pace. Each step listens to it with a hook while it needs samples,
# and lets go when it is done. Every number is in config.py, the GPS
# building blocks in helpers.py, each step in a file of its own.

import argparse
import os
from contextlib import contextmanager

import config
from step0_loop_delay import LoopDelay
from step1_acquisition import Acquisition
from step2_tracking import Tracking
from step3_replica import Replica
from step4_transmit import Transmitter, load_sent, save_sent
from step5_compare import Comparison

import helpers
from common.levels import TX_GAIN_MAX, TX_GAIN_MIN
from common.radio import open_radio
from common.run import run
from common.stream import STREAM_FILE, STREAM_RAW, Ended, Memory, Recording, Stream

TX_GAIN_FORCED = 0.0                    # dB: TX1's highest gain with --force, the chip's own.
TX_POWER_FULL = 28                      # dBm: TX1 at 0 dB at worst, an amplifier behind the chip
                                        # (common/levels.py).


def main():
    args = arguments()

    # The recording's file opened first, before the board is touched: one
    # that cannot be written fails now, not after a run.
    recording = Recording(args.record) if args.record else None
    memory, acquisition, tracking, capture, counts = keeper(args), None, None, None, None
    try:
        with sky(args, recording) as stream:
            acquisition, tracking, capture = steps(args, stream, memory)
            counts = stream.tx_counts() if args.transmit and not args.replay else None
            stream.stop()
    finally:
        # Written with the board let go: after an error or Ctrl-C too, so
        # that no recording is wasted.
        write(memory, recording, capture)
    print(f"\nthe stream: {stream.report()}")
    if counts:
        print(f"the board's transmitter: {counts}")
    if capture is not None:
        step5(acquisition, tracking, capture)


def steps(args, stream, memory):
    """Steps 0 to 4 on the stream, in turn, `memory` (a Memory hook, or
    None) keeping RX1 and RX2 meanwhile: (step 1's Acquisition, step 2's
    Tracking, step 4's Capture), None for those not reached."""
    acquisition = tracking = capture = None
    if memory is not None:
        stream.subscribe(memory, STREAM_RAW)
    try:
        delay = step0(stream) if args.transmit and not args.replay else None
        acquisition, peaks, counter = step1(stream)
        tracking, outputs, counter = step2(stream, peaks, counter)
        step3(acquisition, outputs)
        if args.transmit and outputs:
            capture = step4(args, stream, memory, outputs, counter, delay)
    except Ended:
        print("\nthe sky ended before the steps were done")
    if memory is not None:
        stream.unsubscribe(memory)
    assert not stream.hooks, "a step left its hook behind"
    return acquisition, tracking, capture


def step0(stream):
    """Step 0, the loop's delay (step0_loop_delay.py), with --transmit on the board.
    Intention: how late RX2 hears TX1, so that step 4 can send that much early.
    Outcome:   the delay in samples, to a hundredth or so, from sinc pulses; with
               no pulse heard, the run stops here."""
    print("Step 0, the loop's delay: sinc pulses on TX1, heard back on RX2")
    loop, before = LoopDelay(config), stream.tx_counts()
    delay = loop.run(stream)
    loop.report(delay)
    late = stream.tx_counts()["tx_late"] - before["tx_late"]
    print(f"the board played {late} of the pulses' packets late"
          f"{': they were cut short, and the delay may be off' if late else ''}")
    if delay is None:
        raise SystemExit("stopped after step 0: RX2 heard no pulse from TX1 (README.md: the bench)")
    print()
    return delay


def step1(stream):
    """Step 1, acquisition (step1_acquisition.py).
    Intention: find which satellites are there, by brute force over every
               code, Doppler and code phase, in 100 ms of sky.
    Outcome:   each one's code phase and Doppler, coarse: a quarter chip, 250 Hz."""
    print("Step 1, acquisition: which satellites are there?")
    acquisition = Acquisition(config)
    peaks, counter, samples = acquisition.run(stream)
    rms, peak = helpers.levels(samples)
    print(f"the sky from counter {counter}: noise {100 * rms:.1f} % of full scale rms, peak {100 * peak:.0f} %"
          f"{', CLIPPED: lower GAIN in config.py' if peak >= config.CLIPPED else ''}")
    acquisition.report(peaks)
    return acquisition, peaks, counter


def step2(stream, peaks, counter):
    """Step 2, tracking (step2_tracking.py).
    Intention: lock onto each satellite and follow its code and carrier,
               frame by frame, until all are locked.
    Outcome:   each one's FLL output: its Doppler to about a Hz, its code
               phase, its amplitude; its C/N0."""
    print("\nStep 2, tracking: each one followed, frame by frame, until all are locked")
    tracking = Tracking(config)
    outputs, summaries, counter = tracking.run(stream, peaks, counter)
    tracking.report(summaries)
    return tracking, outputs, counter


def step3(acquisition, outputs):
    """Step 3, re-creation (step3_replica.py).
    Intention: prove the FLL output: make each locked satellite anew from
               it alone, 40 ms of a data bit 0 and a data bit 1.
    Outcome:   step 1 finds each one where its FLL output puts it."""
    print("\nStep 3, re-creation: each locked one made anew from its FLL output, searched by step 1")
    replica = Replica(config)
    replica.compare(acquisition.search(replica.synthetic_sky(outputs)), outputs)


def step4(args, stream, memory, outputs, counter, delay):
    """Step 4, transmission (step4_transmit.py), with --transmit only.
    Intention: the satellites made anew as a test signal on TX1, timed to
               the board's sample counter, heard back on RX2.
    Outcome:   SECONDS of one seamless signal, 40 ms chunks back to back,
               each sent TX_MARGIN ms ahead, none late, step 0's delay
               early; RX1 and RX2 captured. Replayed: the chunks found on
               RX2, what was sent read from beside the recording."""
    if args.replay:
        print("\nStep 4, transmission: replayed, nothing sent; the recording to its end, the chunks found on RX2")
        return Transmitter(config).find(stream, memory, outputs, counter, load_sent(args.replay))
    print(f"\nStep 4, transmission: the {len(outputs)} locked ones on TX1 at {config.TX_GAIN:g} dB, "
          f"for {args.transmit} s, {delay.samples:.3f} samples early, RX1 and RX2 captured")
    return Transmitter(config).run(stream, memory, outputs, counter, args.transmit, early=delay.samples)


def step5(acquisition, tracking, capture):
    """Step 5, comparison (step5_compare.py), with --transmit, the board let go.
    Intention: prove the timing: RX2 against what was sent and against RX1.
    Outcome:   RX2's satellites at the Doppler sent and where step 2 has them,
               step 0's delay undone (0 samples late), the same for all; their
               bits at the chunks' starts; their level as RX1's."""
    print("\nStep 5, comparison: RX2, the synthetic sky heard back, against what was sent and RX1")
    Comparison(config, acquisition, tracking).run(capture)


# The mechanics around the steps: the options, the memory, the sky, the
# recording.

def arguments():
    """The command line's options, checked, with config.py's TX_GAIN."""
    parser = argparse.ArgumentParser(description="A GPS receiver's first three steps, on the sky as it comes; "
                                                 "with --transmit, the synthetic sky sent and compared")
    parser.add_argument("--board", help="the board's address (default: the board this runs on)")
    parser.add_argument("--record", metavar="PREFIX", help="the sky recorded to PREFIX-COUNTER.cs16; with "
                                                           "--transmit, RX1 and RX2 of the whole run, kept in "
                                                           "memory, written after it to PREFIX-COUNTER-rx12.cs16")
    parser.add_argument("--replay", metavar="FILE", help="a recording replayed in place of the board")
    parser.add_argument("--transmit", type=int, metavar="SECONDS",
                        help="steps 0, 4 and 5: the satellites made anew sent on TX1 for SECONDS (20, say), "
                             "by cable and attenuator to RX2 only, and compared")
    parser.add_argument("--force", action="store_true",
                        help=f"config.py's TX_GAIN allowed above the safe {TX_GAIN_MAX:g} dB, up to "
                             f"{TX_GAIN_FORCED:g} dB: only with attenuation enough between TX1 and RX2 "
                             f"for RX2 to stay below its +2.5 dBm")
    args = parser.parse_args()
    highest = TX_GAIN_FORCED if args.force else TX_GAIN_MAX
    if not TX_GAIN_MIN <= config.TX_GAIN <= highest:
        parser.error(f"config.py's TX_GAIN, {config.TX_GAIN:g} dB: from {TX_GAIN_MIN:g} to {TX_GAIN_MAX:g} dB, "
                     f"safe for the receivers (with --force up to {TX_GAIN_FORCED:g} dB)")
    if config.TX_GAIN > TX_GAIN_MAX and args.transmit and not args.replay:
        print(f"Warning: TX1 at {config.TX_GAIN:g} dB, {config.TX_GAIN - TX_GAIN_MAX:g} dB above the safe "
              f"{TX_GAIN_MAX:g} dB (--force): up to about {TX_POWER_FULL + config.TX_GAIN:+.0f} dBm on the cable, "
              f"RX2 takes +2.5 dBm at most\n")
    if args.transmit is not None and args.transmit < 1:
        parser.error(f"--transmit {args.transmit}: a whole number of seconds, at least 1")
    found = STREAM_FILE.search(args.replay or "")
    if args.transmit and args.replay and not (found and found.group(2)):
        parser.error("--transmit with --replay needs a recording of RX1 and RX2, PREFIX-COUNTER-rx12.cs16")
    return args


def keeper(args):
    """With --transmit, the Memory hook that keeps RX1 and RX2 from the
    first frame to the last: made, and its memory mapped, before the board
    runs; replayed, room for the whole recording. None without."""
    if not args.transmit:
        return None
    frames = os.path.getsize(args.replay) // (config.FRAME * 2 * 4) if args.replay \
        else (args.transmit + config.RECORD_EXTRA) * 1000
    return Memory(config.FRAME, 2, frames)


@contextmanager
def sky(args, recording):
    """The sky as a stream of 1 ms frames: replayed from --replay, or live
    from the board in 2R2T, RX1 alone, or with --transmit RX1 and RX2, and
    TX1 at TX_GAIN; TX2 always as quiet as it goes; recorded to
    `recording` (None: not), but for --transmit."""
    if args.replay:
        with Stream.replay(args.replay, config.RATE, config.FRAME,
                           record=None if args.transmit else recording) as stream:
            yield stream
        return
    with open_radio(args.board, config.L1, config.RATE, config.MTU, both=True) as radio:
        radio.tx.set_gain(config.TX_GAIN if args.transmit else TX_GAIN_MIN, channel=1)   # Else the lowest.
        radio.tx.set_gain(TX_GAIN_MIN, channel=2)              # Terminated, and sent zeros.
        # RX1 and RX2 each at a fixed gain of its own: setting it switches the
        # channel's gain control to manual, so no automatic gain control
        # changes the levels.
        radio.rx.set_gain(config.GAIN, channel=1)
        radio.rx.set_gain(config.GAIN_RX2, channel=2)
        # With --transmit nothing is written while the board runs: --record
        # writes what the Memory hook kept afterwards, not the stream.
        with Stream.live(radio, config.FRAME, config.SETS, record=None if args.transmit else recording,
                         transmit=args.transmit, channels=2 if args.transmit else 1) as stream:
            yield stream


def write(memory, recording, capture):
    """What `memory` kept written to `recording`, and what step 4 sent
    beside it, when both are there; a recording that never got a frame
    (the board out of reach, say) removed, nothing left behind."""
    if memory is not None and recording is not None:
        path = memory.save(recording)
        if path:
            missed = f"; {memory.missed} frames after the first {len(memory.pairs) / 1000:g} s not kept"
            print(f"\nRX1 and RX2 of the whole run, {memory.kept / 1000:.3f} s, recorded to {path}"
                  f"{missed if memory.missed else ''}")
            if capture is not None and capture.chunks:
                print(f"what was sent, to {save_sent(capture, path)}")
    if recording is not None:
        recording.discard()


if __name__ == "__main__":
    run(main)
