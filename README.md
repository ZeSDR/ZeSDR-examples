[![test](https://github.com/ZeSDR/ZeSDR-examples/actions/workflows/test.yml/badge.svg)](https://github.com/ZeSDR/ZeSDR-examples/actions/workflows/test.yml)

# ZeSDR examples

Small, complete Python programs that use a [ZeSDR](https://github.com/ZeSDR/ZeSDR) board's radio
to teach signal processing. Each example reads from top to bottom as its lesson: what is
measured, why each step is done, and the maths behind it, with the numbers at its default
settings. The simplest is one file; a longer one is a file per step, run in turn by one
program. The radio's mechanics (logging in, network packets and their timing, the board's
settings) are kept out of the examples, in [common](common).

| Example | What it shows |
|---|---|
| [tone-phase](examples/tone-phase) | The simplest: the radio chip's own tone from TX1, split into a still short cable to RX1 and a long cable you move to RX2; the board's downmixers bring it to 0 Hz, its phase is measured 1000 times a second on each receiver, RX1's taken off RX2's, and drawn live: the cable's movement in micrometres |
| [gps](examples/gps) | A GPS receiver's first steps on the sky as it comes, an antenna on RX1: every satellite found by a brute-force FFT search, followed by its code and frequency loops until locked, and made anew from what the loops found. With `--transmit`, on a bench where TX1 is cabled to RX2, that sky sent as a test signal timed to the board's sample counter and heard back: every satellite where it should be, to a hundredth of a sample |

## How an example reaches the radio

```mermaid
flowchart LR
    subgraph computer["Your computer"]
        example["an example<br/>(the lesson: signal processing)"]
        common["common/<br/>(open_radio, Stream, Downmixed, LiveChart, ...)"]
        client["zesdr_client<br/>(ZeSDR's Python client)"]
        example --> common --> client
    end
    subgraph board["ZeSDR board"]
        server["radio server<br/>(settings, lease)"]
        stream["gateware's IQ stream<br/>(samples over UDP)"]
        chip["AD936x<br/>TX1, TX2, RX1, RX2"]
        server --> chip
        stream <--> chip
    end
    client -->|"requests over TLS"| server
    client <-->|"sample packets, up to 1 Gbit/s"| stream
```

The board's settings go to its radio server; the samples bypass it, as UDP packets the gateware
sends and takes at the wire's speed. An example calls `common`, which keeps both conversations
out of the lesson.

## Setting up

On Ubuntu, in a clone with its submodule (ZeSDR, which brings the radio's Python client,
`zesdr_client`):

```sh
git clone --recurse-submodules --shallow-submodules <this repository's URL>
cd ZeSDR-examples

# Once: protoc with its .proto files and Python's venv (sudo apt, only what is missing),
# the submodules
make depend

# The one Python environment of every example: ZeSDR's client, NumPy, SciPy
make venv
source .venv/bin/activate
```

`make venv` downloads the gateware's release 0.1 from zesdr.org once (into
`ZeSDR/cache/gateware`, each file checked against its SHA-256), as the client reads the radio's
packets by the formats it describes; `make venv VERSION=<version>` takes another release.
Every example shares `.venv` and [requirements.txt](requirements.txt). `make test` runs the
tests, which need no board; `make help` lists the targets.

The board must run ZeSDR's firmware, with your SSH public key on it: [ZeSDR's
README](https://github.com/ZeSDR/ZeSDR#from-a-microsd-card-then-for-good) walks through both.
The first connection to a board asks you to compare and pin its certificate.

## Your computer's network

tone-phase's downmixed streams are small: any network port the board is on will do. gps
streams 16 MB a second (32 MB with `--transmit`) in Ethernet's normal 1500-byte frames, best
over a wired gigabit link. Before a stream starts, the client checks your computer and prints
each finding with the command that mends it, ready to paste. The examples raise the board's
own limits themselves for as long as they run.

## Running an example

With the environment active, from anywhere:

```sh
python3 examples/tone-phase/tone_phase.py --board zesdr-XXXX.local
python3 examples/gps/run.py --board zesdr-XXXX.local
```

Each example's README says what it needs (cables, attenuators), what it prints and how to read
it. Every example takes the radio's lease while it runs: a program that holds the radio makes it
wait its turn.

> [!CAUTION]
> Transmit only into a cable or a load, best through an attenuator, or on a frequency and at a
> power you are allowed to use. The examples keep the transmitter low enough that a cable from
> TX1 straight into RX1 does not harm the receiver. gps's `--transmit` sends a GPS signal on
> L1: by cable to RX2 only, never to an antenna, as its README's bench shows.

## The repository

| Path | What it holds |
|---|---|
| [examples](examples) | one directory per example: its program, its README, and the recordings it makes (not tracked) |
| [common](common) | what the examples share: the radio set up (`open_radio`), the receivers' samples (`Receiver`, `Downmixed`), the stream of frames, recorded and replayed and sent on TX1 (`Stream`, `Memory`, `Recording`), the levels (`level_received`), the charts, `run()` |
| [tests](tests) | the tests of the examples' signal processing and of `common`, against stand-ins, without a board |
| `ZeSDR` | the submodule: the radio server's Python client in `ZeSDR/host` |

## Licence

Apache License 2.0: see [LICENSE](LICENSE). This repository was edited using AI tools.
