#
# wavfile.py: a 16-bit mono WAV file, written as it comes and finished on close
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
# A WAV file starts with a header that says how long its data is, a
# length known only at the end. Python's wave module writes a provisional
# header and patches the lengths in when the file is closed; MonoWav
# closes it in its `with` block's end, also when Ctrl-C ends the program,
# so that every player reads the whole recording.
#
# The name given is a new file: an existing file is never overwritten
# (FileExistsError); its directory is made when missing. With a `length`
# in seconds the file takes that much and no more, and `full` says when
# it has it.

import os
import wave

import numpy as np

WAV_SAMPLE_SIZE = 2                     # Bytes a sample: 16-bit PCM.
WAV_FULL_SCALE = 32767                  # The 16-bit sample's largest value.


class MonoWav:
    """A new 16-bit mono WAV file at `path`, `rate` samples a second, at
    most `length` seconds long (None: no limit), as a context manager.
    `frames` counts the samples written, `clipped` those beyond full
    scale."""

    def __init__(self, path, rate, length=None):
        """Creates the file, and its directory when missing;
        FileExistsError when `path` exists."""
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.file = open(path, "xb")
        try:
            self.wav = wave.open(self.file, "wb")
            self.wav.setnchannels(1)
            self.wav.setsampwidth(WAV_SAMPLE_SIZE)
            self.wav.setframerate(rate)
        except BaseException:
            self.file.close()
            raise
        self.path, self.rate, self.frames, self.clipped = path, rate, 0, 0
        self.limit = None if length is None else round(length * rate)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def write(self, values):
        """`values` (real, full scale +-1.0) appended as 16-bit samples,
        clipped to full scale; beyond the length, dropped."""
        x = np.asarray(values, np.float64)
        if self.limit is not None:
            x = x[:max(self.limit - self.frames, 0)]
        self.clipped += int(np.count_nonzero(np.abs(x) > 1))
        pcm = np.round(np.clip(x, -1, 1) * WAV_FULL_SCALE).astype("<i2")
        self.wav.writeframesraw(pcm.tobytes())
        self.frames += len(pcm)

    @property
    def full(self):
        """Whether the file has its length."""
        return self.limit is not None and self.frames >= self.limit

    @property
    def seconds(self):
        """The recording's length so far, in seconds."""
        return self.frames / self.rate

    def close(self):
        """The header's lengths written, the file closed."""
        try:
            self.wav.close()
        finally:
            self.file.close()
