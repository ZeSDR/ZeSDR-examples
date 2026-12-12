#
# run.py: an example's main() run, with the errors a user can mend in one line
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
#     if __name__ == "__main__":
#         run(main)
#
# A board that cannot be reached, a certificate that does not match its
# pin, a radio that refuses a request, packets that stop coming, a file
# that already exists: these are not bugs, and a traceback says nothing
# useful about them. run() shows each as one line in ZeSDR's tools' style
# (an Error label, red on a terminal), with a hint where one helps, and
# ends with status 1. Ctrl-C ends quietly with status 130. Anything else
# is a bug, and keeps its traceback.

import sys

from zesdr_client import PinError, ZesdrError
from zesdr_client.report import Style, report

RUN_FAILED = 1                          # The exit status after an error shown.
RUN_INTERRUPTED = 130                   # The exit status after Ctrl-C, the shell's.
RUN_HINTS = {                           # A hint for some errors, by their type.
    ConnectionError: "for example: --board zesdr-XXXX.local",
    TimeoutError: "the board's packets stopped coming: the network checks above say what to mend",
}


def run(main):
    """Calls main(); an error a user can mend shown in one line, Ctrl-C
    ended quietly."""
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(RUN_INTERRUPTED)
    except (OSError, PinError, ZesdrError) as e:
        Style().error(str(e))
        hint = next((text for kind, text in RUN_HINTS.items() if isinstance(e, kind)), None)
        if hint:
            report("Try", hint)
        sys.exit(RUN_FAILED)
