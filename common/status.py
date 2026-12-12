#
# status.py: one live line of figures on the terminal, and messages above it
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
# A program that runs for a while shows how it is doing on one line,
# redrawn in place on standard error, in ZeSDR's tools' style: a label in
# colour, its number bold, its unit dim (plain text when the output is no
# terminal, or NO_COLOR is set). say() prints a message above it.
#
#     with Status() as status:
#         if status.due():
#             status.show(("RSSI", f"{rssi:.1f}", "dBFS"), ("lost", "0", ""))

import sys
import time

from zesdr_client.report import (REPORT_BOLD, REPORT_CYAN, REPORT_DIM, REPORT_REDRAW, REPORT_RESET,
                                 colour_on)

STATUS_EVERY = 0.25                     # Seconds between two redraws at least.


class Status:
    """The live line on standard error, as a context manager that ends it
    with a new line."""

    def __init__(self, stream=sys.stderr):
        """Takes the stream; colour when it is a terminal that shows it."""
        self.stream = stream
        self.colour = colour_on(stream, False, "auto")
        self.shown, self.live = 0.0, False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.end()
        return False

    def due(self):
        """Whether STATUS_EVERY has passed since the line was drawn."""
        return time.monotonic() - self.shown >= STATUS_EVERY

    def paint(self, text, style):
        """`text` in `style` when colour is on."""
        return f"{style}{text}{REPORT_RESET}" if self.colour and text else text

    def show(self, *fields):
        """The line redrawn: each field (label, number, unit)."""
        parts = [f"{self.paint(label, REPORT_CYAN)} {self.paint(number, REPORT_BOLD)}"
                 + (f" {self.paint(unit, REPORT_DIM)}" if unit else "") for label, number, unit in fields]
        redraw = REPORT_REDRAW if self.stream.isatty() else ""
        end = "" if self.stream.isatty() else "\n"
        self.stream.write(redraw + "  ".join(parts) + end)
        self.stream.flush()
        self.shown, self.live = time.monotonic(), self.stream.isatty()

    def say(self, text):
        """A message on a line of its own, above the live line."""
        self.end()
        self.stream.write(text + "\n")
        self.stream.flush()

    def end(self):
        """The live line left as it is, the cursor on a new line."""
        if self.live:
            self.stream.write("\n")
            self.stream.flush()
            self.live = False
