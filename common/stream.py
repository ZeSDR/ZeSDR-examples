#
# stream.py: the receivers' samples as they come, frame by frame, to whoever listens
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
#     recording = Recording("recordings/sky")   # Opened at once: before the board is touched.
#     with Stream.live(radio, frame=4096, sets=256, record=recording) as sky:
#         sky.subscribe(hook)                   # hook(counter, samples), every frame of RX1
#         ...
#     with Stream.live(radio, frame=4096, sets=128, channels=2, transmit=True) as sky:
#         sky.subscribe(hook, channel=2)        # RX2's frames
#         sky.transmit(samples, counter)        # TX1 from `counter` on
#     with Stream.replay("recordings/sky-409600.cs16", rate=4.096e6, frame=4096) as sky:
#         ...
#
# A thread of its own receives the packets of RX1 (with channels=2, of
# RX1 and RX2) all the time and cuts them into frames of `frame` samples,
# kept as the board's own 12-bit values in int16: (frame, channels, 2),
# each instant's channels, each I and Q, a .cs16 recording's layout. Each
# frame goes, as soon as its last sample is in, to every hook subscribed:
# hook(counter, samples), the board's sample counter of the frame's first
# sample and the frame of the hook's channel (complex64, full scale 1,
# made once a frame for all such hooks), or with STREAM_RAW the int16
# frame itself; read-only, a hook may keep it. Both channels' frames are
# sampled at the same instants and carry the same counter. Only then is
# it recorded, so the time from the board to a hook is a packet's.
#
# Frames line up with the counter: each starts where the counter is a
# multiple of `frame`, so successive frames are exactly `frame` apart. A
# lost packet leaves zeros in its place, and a gap of whole frames still
# gives those frames, as zeros: every sample keeps its instant, and `lost`
# counts the packets missing.
#
# Hooks run on the stream's thread, one after the other, and must return
# quickly: live, all of them together must take less than a frame's time,
# or the socket's buffer fills. `slowest` is the longest a frame's hooks
# took. A hook may subscribe or unsubscribe hooks, also itself; the
# change holds from the next frame. An exception in a hook stops the
# stream, and comes back from wait() and from leaving the block.
#
# A recording (Recording) is opened for writing the moment it is made,
# under a provisional name, PREFIX.part, so that one that cannot be written
# fails before anything else is done; once the first frame's counter is
# known and the stream is done, it is named after it, over a file of that
# name already there. It is the int16 frames as they are, the samples' own
# 12-bit integers as 16-bit I and Q, interleaved, little-endian, nothing
# else: PREFIX-COUNTER.cs16, COUNTER the first frame's counter. With two
# channels each sample instant is RX1's I and Q, then RX2's, and the name
# says so: PREFIX-COUNTER-rx12.cs16. A writer thread of its own writes it,
# so a slow disk never holds up a hook. A Memory hook keeps the frames in
# memory instead, and writes them to a Recording once the stream is done.
# A Recording that never got a frame is discarded, its file removed. A replay reads such a file and gives
# its frames, with their counters, at the pace of the sample rate (with
# realtime, the default), as the board would. It begins with the first
# wait(), so that hooks subscribed before it get the first frame.
#
# Live with `transmit`, the stream also sends: transmit(samples, counter)
# plays samples on TX1 from the board's sample counter `counter` on, the
# same counter the frames carry. Each packet carries TX2's samples too,
# all zeros, so TX2 stays silent whatever the chip's mode. transmit()
# makes all the packets at once and queues them, if the board's transmit
# ring, as its latest packet announced it (`free`), has room for them; a
# sender's thread of its own sends them on the stream's socket, never
# faster than the board's gigabit link takes them.

import os
import queue
import re
import select
import socket
import threading
import time
from contextlib import contextmanager

import numpy as np

from zesdr_client.iq import IQ_FULL_SCALE, pack
from bitqan.iqstream.packets import (IQ_FREE_KB_MORE, IQ_FREE_UNIT, IQ_HEADER_SIZE, IQ_READER, IQ_SAMPLE_SIZE,
                                     IQ_TYPE_SAMPLES)

from .receive import Receiver

STREAM_BATCH = 256                      # Packets taken in one go at most.
STREAM_POLL = 0.05                      # Seconds a wait looks again whether the stream still runs.
STREAM_SILENCE = 2.0                    # Seconds without a packet before TimeoutError.
STREAM_FILE = re.compile(r"-(\d+)(-rx12)?\.cs16$")   # A recording's name: its first frame's counter, both channels.
STREAM_TX_COUNTS = ("tx_packets", "tx_late", "tx_overflow", "tx_unknown", "tx_flushed", "tx_fault")
STREAM_PAIR = np.dtype("<i2")           # A sample's I or Q, as the board's 12 bits in 16, little-endian.
STREAM_RAW = "raw"                      # The channel of a hook that takes the int16 frame itself.
STREAM_BOTH = 3                         # The channel mask of RX1 and RX2, and of TX1 and TX2.
STREAM_LINK_MBIT = 950                  # Mbit/s on the wire the sender keeps below: the board's gigabit.
STREAM_BURST = 4                        # Packets the sender sends back to back at most.
# Bytes on the wire around a UDP payload: IPv4 and UDP's headers (28),
# Ethernet's (14), its checksum (4), preamble (8) and the gap between two
# frames (12).
STREAM_WIRE_SIZE = 28 + 14 + 4 + 8 + 12


def pairs_of(data, count):
    """`count` samples from the bytes `data` as the board packed them, as
    int16 (count, 2), I and Q: each record's bytes joined into one integer
    (the first byte lowest), then each field shifted up to the top of 32
    bits and back down, which keeps its sign. Where the fields sit is the
    IQ stream format's own description, IQ_READER.sample."""
    record = IQ_READER.sample
    raw = np.frombuffer(data, np.uint8, count * record.size).reshape(count, record.size)
    word = np.zeros(count, np.int32)
    for byte in range(record.size):
        word |= raw[:, byte].astype(np.int32) << (8 * byte)
    out = np.empty((count, 2), STREAM_PAIR)
    for k, place in enumerate(record.places):                   # I, then Q.
        bits = place.field.bits
        out[:, k] = (word << (32 - place.bit - bits)) >> (32 - bits)
    return out


class Ended(Exception):
    """The stream ended (its file's end, `seconds`, stop()) before what was
    waited for happened."""


class Stream:
    """Frames of RX1, or of RX1 and RX2, to the hooks subscribed, from the
    board or a file."""

    def __init__(self, frame, rate, record=None, channels=1):
        """Takes the frame's samples, the sample rate, a Recording to
        record to (or a prefix, for one opened at once; None: none) and
        the channels, 1 (RX1) or 2 (RX1, RX2)."""
        if isinstance(record, str):
            record = Recording(record)
        self.frame, self.rate, self.record, self.channels = frame, rate, record, channels
        self.recorded = None                    # The first frame recorded's counter.
        self.hooks = []                         # Replaced whole, never changed: safe to read anywhere.
        self.frames = self.lost = 0
        self.slowest = 0.0
        self.recording = None                   # The recording's path, once its first frame is known.
        self.ended, self.error = threading.Event(), None
        self.waited = threading.Event()         # wait() was called, or the stream stopped: a replay begins.
        self.writes = queue.Queue()
        self.threads = []
        self.iq, self.sets, self.free = None, None, 0       # Live with transmit: the IQ, a sent packet's sets, the ring's room,
        self.sends, self.queued = queue.Queue(), 0          # the packets queued for the sender, their bytes,
        self.tx_before = {}                                 # and the board's transmit counts at the start.

    # The hooks.

    def subscribe(self, hook, channel=1):
        """`hook` called with every frame of `channel` (1: RX1, 2: RX2;
        None: every channel's, as (channels, frame); STREAM_RAW: the int16
        frame, (frame, channels, 2)) from the next one on."""
        if channel not in (None, STREAM_RAW) and not 1 <= channel <= self.channels:
            raise ValueError(f"channel {channel}: this stream has {self.channels}")
        self.hooks = self.hooks + [(hook, channel)]

    def unsubscribe(self, hook):
        """`hook` no longer called, from the next frame on."""
        self.hooks = [(h, c) for h, c in self.hooks if h != hook]   # Equal, not the same: a bound method is new each time.

    def deliver(self, counter, pairs):
        """One frame, `pairs` (frame, channels, 2) int16, to every hook, as
        it is or as complex64 (channels, frame), the hook's channel's row;
        then to the recording."""
        pairs.flags.writeable = False
        started = time.perf_counter()
        hooks, samples = self.hooks, None
        if any(channel != STREAM_RAW for _, channel in hooks):     # Made once, for all that take it.
            samples = np.empty((self.channels, self.frame), np.complex64)
            samples.real, samples.imag = pairs[:, :, 0].T, pairs[:, :, 1].T
            samples *= np.float32(1 / IQ_FULL_SCALE)
            samples.flags.writeable = False
        for hook, channel in hooks:
            hook(counter, pairs if channel == STREAM_RAW else samples if channel is None else samples[channel - 1])
        self.slowest = max(self.slowest, time.perf_counter() - started)
        self.frames += 1
        if self.record is not None:
            if self.recorded is None:
                self.recorded = counter
                self.threads.append(self.start(self.write, self.record.file))
            self.writes.put(pairs)

    # Running and ending.

    def start(self, target, *args):
        """`target(*args)` in a thread of its own, which ends the stream
        when it returns or raises."""
        def body():
            try:
                target(*args)
            except BaseException as e:          # Kept for wait() and the block's end.
                self.error = self.error or e
            finally:
                self.ended.set()
        thread = threading.Thread(target=body, daemon=True)
        thread.start()
        return thread

    def stop(self):
        """Ends the stream after the frame it is on."""
        self.ended.set()
        self.waited.set()                       # A replay never waited for ends too.

    def wait(self, event=None, seconds=None):
        """Waits until `event` is set (None: until the stream ends), or for
        `seconds`. The stream's error raises here; Ended when the stream
        ends first. The first call begins a replay."""
        self.waited.set()
        deadline = None if seconds is None else time.monotonic() + seconds
        while not (event is not None and event.is_set()):
            if self.error is not None:
                raise self.error
            if self.ended.is_set():
                if event is None:
                    return
                raise Ended("the stream ended before what was waited for happened")
            if deadline is not None and time.monotonic() >= deadline:
                return
            # Asleep on the event itself, so that it wakes the moment the
            # event is set; on the stream's end it looks every STREAM_POLL.
            (event or self.ended).wait(STREAM_POLL)

    def finish(self):
        """The threads stopped, the recording finished and named; the
        error raised."""
        self.stop()
        self.writes.put(None)
        for thread in self.threads:
            thread.join()
        if self.record is not None:
            self.recording = self.record.finish(self.recorded, self.channels)
        if self.error is not None:
            raise self.error

    def write(self, f):
        """The writer's thread: each int16 frame as it is: 16-bit I and Q,
        interleaved, each instant's channels in turn, to the open file `f`."""
        while (pairs := self.writes.get()) is not None:
            f.write(memoryview(pairs).cast("B"))

    # Transmitting.

    def transmit(self, samples, counter):
        """`samples` (complex64, full scale 1, whole packets of `sets`)
        played on TX1 from the board's sample counter `counter` on, TX2 all
        zeros meanwhile: packets of `sets` sample sets, each for the
        counter of its first, all made at once here and queued for the
        sender's thread, which sends them paced to the board's link.
        ValueError without a transmit path (a replay, or live without
        `transmit`), for samples that are not whole packets, or when the
        ring has not room for them besides those queued."""
        if self.iq is None:
            raise ValueError("this stream has no transmitter: live, with transmit=True")
        if len(samples) % self.sets:
            raise ValueError(f"{len(samples)} samples are not whole packets of {self.sets}")
        count, size = len(samples) // self.sets, IQ_HEADER_SIZE + self.sets * 2 * IQ_SAMPLE_SIZE

        # Every packet at once, a row each of one array: the headers written
        # as records, TX1's samples packed in one go, TX2's bytes left zero.
        datagrams = np.zeros((count, size), np.uint8)
        heads = np.ndarray(count, IQ_READER.header.dtype, datagrams, strides=(size,))
        heads["type"], heads["free_kb"], heads["sets"], heads["channels"] = \
            IQ_TYPE_SAMPLES, IQ_FREE_KB_MORE, self.sets, STREAM_BOTH
        heads["counter"] = counter + self.sets * np.arange(count)
        sets = np.ndarray((count, self.sets, 2, IQ_SAMPLE_SIZE), np.uint8, datagrams, IQ_HEADER_SIZE,
                          (size, 2 * IQ_SAMPLE_SIZE, IQ_SAMPLE_SIZE, 1))
        sets[:, :, 0] = np.frombuffer(pack(samples, 1), np.uint8).reshape(count, self.sets, IQ_SAMPLE_SIZE)
        if datagrams.size > self.free - self.queued:
            raise ValueError(f"{datagrams.size} bytes do not fit the board's transmit ring, {self.free} bytes free, "
                             f"{self.queued} queued")
        self.queued += datagrams.size
        self.sends.put(datagrams)

    def sender(self):
        """The sender's thread: the packets queued, in turn, never faster
        than STREAM_LINK_MBIT on the wire (a token bucket: at most
        STREAM_BURST packets back to back). The board's port runs at a
        gigabit, this computer's may run faster: a burst sent faster is
        squeezed into a switch's small buffer, which drops what does not
        fit."""
        while not self.ended.is_set():
            try:
                datagrams = self.sends.get(timeout=STREAM_POLL)
            except queue.Empty:
                continue
            per_second = STREAM_LINK_MBIT * 1e6 / ((datagrams.shape[1] + STREAM_WIRE_SIZE) * 8)
            tokens, filled = float(STREAM_BURST), time.monotonic()
            for datagram in datagrams:
                while tokens < 1:
                    now = time.monotonic()
                    tokens, filled = min(tokens + (now - filled) * per_second, STREAM_BURST), now
                    if tokens < 1:
                        time.sleep((1 - tokens) / per_second)
                self.iq.socket.send(datagram)
                tokens -= 1
            self.queued -= datagrams.size
            self.free -= datagrams.size

    def tx_counts(self):
        """The board's transmit counts (stream_get's tx_*) since the stream
        began: packets played, late, overflowed and the rest (the board's
        own counts run on from session to session); {} without a
        transmitter."""
        if self.iq is None:
            return {}
        reply = self.iq.radio.request("stream_get")
        now = {name: getattr(reply, name) for name in STREAM_TX_COUNTS}
        return {name: now[name] - self.tx_before.get(name, 0) for name in STREAM_TX_COUNTS}

    def report(self):
        """One line: frames, packets lost, the slowest frame's hooks."""
        return (f"{self.frames} frames ({self.frames * self.frame / self.rate:.3f} s), {self.lost} packets lost, "
                f"hooks at most {1e3 * self.slowest:.2f} ms a frame"
                f"{f', recorded to {self.recording}' if self.recording else ''}")

    # The two sources: the board, and a file.

    @classmethod
    @contextmanager
    def live(cls, radio, frame, sets, record=None, transmit=False, channels=1):
        """RX1 of `radio` (set up, holding the lease; with channels=2, RX1
        and RX2) in packets of `sets` sample sets, as frames of `frame`;
        recorded to the Recording `record` when given. With `transmit`,
        transmit switched on too, for transmit(), which needs the chip in
        2R2T; else nothing transmitted."""
        with Receiver(radio, sets, mask=(1 << channels) - 1, transmit=transmit, checks=False) as rx:
            stream = cls(frame, rx.rate, record, channels)
            if transmit:                                        # Sent in packets of `sets` too.
                stream.iq, stream.sets = rx.iq, sets
                stream.tx_before = stream.tx_counts()           # The board's counts so far.
                stream.threads.append(stream.start(stream.sender))
            rx.iq.drain()
            stream.threads.append(stream.start(stream.receive, rx.iq.socket, sets))
            try:
                yield stream
            finally:
                stream.finish()

    @classmethod
    @contextmanager
    def replay(cls, path, rate, frame, realtime=True, record=None):
        """The recording at `path` (PREFIX-COUNTER.cs16) as frames of
        `frame`, at `rate` samples a second when `realtime`, else as fast as
        the hooks take them; two channels for PREFIX-COUNTER-rx12.cs16.
        It begins with the first wait(): hooks subscribed before it get
        every frame. ValueError for a name without its counter."""
        found = STREAM_FILE.search(str(path))
        if found is None:
            raise ValueError(f"{path}: a recording is named PREFIX-COUNTER.cs16 (or PREFIX-COUNTER-rx12.cs16 "
                             f"for RX1 and RX2), COUNTER its first frame's counter")
        stream = cls(frame, rate, record, 2 if found.group(2) else 1)
        stream.threads.append(stream.start(stream.play, path, int(found.group(1)), realtime))
        try:
            yield stream
        finally:
            stream.finish()

    def receive(self, sock, sets):
        """The live thread: the packets waiting taken in one go (their
        headers read as one array, their samples decoded in one call), then
        each put into its frame by its counter; each frame delivered once
        full."""
        n, mask = self.channels, (1 << self.channels) - 1
        size = IQ_HEADER_SIZE + sets * n * IQ_SAMPLE_SIZE
        slot = size + 1                                         # A byte more: a longer datagram shows.
        batch = bytearray(slot * STREAM_BATCH)
        view = memoryview(batch)
        heads = np.ndarray(STREAM_BATCH, IQ_READER.header.dtype, batch, strides=(slot,))
        bodies = np.ndarray((STREAM_BATCH, size - IQ_HEADER_SIZE), np.uint8, batch, IQ_HEADER_SIZE, (slot, 1))
        sock.settimeout(None)                   # Blocking, for transmit()'s sends; waited for by select().
        start, buffer, expected, heard = None, None, None, time.monotonic()
        while not self.ended.is_set():
            if not select.select([sock], [], [], STREAM_POLL)[0]:
                if time.monotonic() - heard > STREAM_SILENCE:
                    raise TimeoutError(f"no packet from the board for {STREAM_SILENCE} s")
                continue

            # Every datagram waiting, each into its slot, without waiting more.
            lengths = []
            try:
                while len(lengths) < STREAM_BATCH:
                    k = len(lengths)
                    lengths.append(sock.recv_into(view[k * slot:(k + 1) * slot], slot, socket.MSG_DONTWAIT))
            except BlockingIOError:
                pass
            head = heads[:len(lengths)]
            good = (np.array(lengths) == size) & (head["type"] == IQ_TYPE_SAMPLES) \
                & (head["sets"] == sets) & (head["channels"] == mask)
            if not good.any():
                continue
            heard = time.monotonic()
            self.free = int(head["free_kb"][good][-1]) * IQ_FREE_UNIT      # The transmit ring's room.
            decoded = pairs_of(bodies[:len(lengths)][good].tobytes(), int(good.sum()) * sets * n)
            for counter, samples in zip(head["counter"][good].tolist(), decoded.reshape(-1, sets, n, 2)):
                if expected is not None:
                    if counter < expected:                      # Late or twice: its place has passed.
                        continue
                    self.lost += (counter - expected) // sets
                expected = counter + sets

                # The first frame starts at the first multiple of `frame` from here.
                if start is None:
                    start = -(-counter // self.frame) * self.frame
                    buffer = np.zeros((self.frame, n, 2), STREAM_PAIR)

                # The packet's samples into their frames, every frame full delivered.
                while len(samples):
                    if counter + len(samples) <= start:         # All before the frame.
                        break
                    if counter < start:                         # Its start before the frame.
                        samples, counter = samples[start - counter:], start
                    if counter >= start + self.frame:           # Past the frame: deliver it as it is.
                        self.deliver(start, buffer)
                        start, buffer = start + self.frame, np.zeros((self.frame, n, 2), STREAM_PAIR)
                        continue
                    at = counter - start
                    part = min(len(samples), self.frame - at)
                    buffer[at:at + part] = samples[:part]
                    samples, counter = samples[part:], counter + part
                    if at + part == self.frame:                 # Its last sample in: deliver now.
                        self.deliver(start, buffer)
                        start, buffer = start + self.frame, np.zeros((self.frame, n, 2), STREAM_PAIR)

    def play(self, path, first, realtime):
        """The replay's thread: from the first wait() on, the file a frame
        at a time, at the pace of the sample rate when `realtime`."""
        self.waited.wait()
        began = time.monotonic()
        with open(path, "rb") as f:
            for k in range(1 << 62):
                if self.ended.is_set():
                    return
                data = f.read(self.frame * 4 * self.channels)
                if len(data) < self.frame * 4 * self.channels:  # The file's end.
                    return
                pairs = np.frombuffer(data, STREAM_PAIR).reshape(self.frame, self.channels, 2)
                if realtime:
                    delay = began + k * self.frame / self.rate - time.monotonic()
                    if delay > 0:
                        time.sleep(delay)
                self.deliver(first + k * self.frame, pairs)


class Memory:
    """A hook that keeps a stream's frames in memory, as they come, from
    its first on: subscribed with STREAM_RAW, each int16 frame copied into
    one array made and filled beforehand (so that its memory is all mapped
    before the board runs), until the array is full. Nothing is written
    meanwhile; save() writes what it kept as a recording afterwards."""

    def __init__(self, frame, channels, frames):
        """Room for `frames` frames of `frame` samples of `channels`."""
        self.frame, self.channels = frame, channels
        self.pairs = np.empty((frames, frame, channels, 2), STREAM_PAIR)
        self.pairs.fill(0)
        self.first, self.kept, self.missed = None, 0, 0

    def __call__(self, counter, pairs):
        """The hook: the frame at `counter` kept, while there is room."""
        if self.kept == len(self.pairs):
            self.missed += 1
            return
        if self.first is None:
            self.first = counter
        self.pairs[self.kept] = pairs
        self.kept += 1

    def frames(self, counter, count):
        """The `count` frames kept from `counter` on, (count, frame,
        channels, 2), a view; ValueError for frames not kept."""
        k = (counter - self.first) // self.frame if self.first is not None else -1
        if k < 0 or k + count > self.kept:
            raise ValueError(f"frames from counter {counter} on, {count} of them, are not all kept "
                             f"({self.kept} from {self.first} on)")
        return self.pairs[k:k + count]

    def save(self, recording):
        """What was kept written to the Recording `recording`, opened
        before, and named PREFIX-COUNTER.cs16 (two channels: -rx12.cs16);
        its path."""
        recording.file.write(memoryview(self.pairs[:self.kept]).cast("B"))
        return recording.finish(self.first, self.channels)


class Recording:
    """A recording's file, opened for writing, truncated, the moment it is
    made, under PREFIX.part: a path that cannot be written fails before
    anything else is done. finish() names it after its first frame's
    counter, PREFIX-COUNTER.cs16 (two channels: PREFIX-COUNTER-rx12.cs16),
    over a file of that name there already. A PREFIX given as a file name,
    ending in .cs16, loses it."""

    def __init__(self, prefix):
        """Opens PREFIX.part."""
        self.prefix = prefix[:-len(".cs16")] if prefix.endswith(".cs16") else prefix
        self.part = f"{self.prefix}.part"
        self.file = open(self.part, "wb")

    def finish(self, first, channels):
        """Closed and named after `first`, the first frame's counter, for
        `channels`: its path; None, and nothing left, without a frame."""
        self.file.close()
        if first is None:
            os.remove(self.part)
            return None
        path = f"{self.prefix}-{first}{'-rx12' if channels == 2 else ''}.cs16"
        os.replace(self.part, path)
        return path

    def discard(self):
        """PREFIX.part closed and removed, unless finish() came first."""
        if not self.file.closed:
            self.finish(None, 1)
