# tone-phase: a cable's movement, live, as the phase of the chip's own tone

The simplest way to watch a cable move with a ZeSDR board. The radio chip plays a tone of its
own on TX1; a splitter divides it between the two receivers, RX1 through a short cable kept
still and RX2 through a long cable, the one you move. The board's downmixers bring the tone to
0 Hz, the program measures its phase 1000 times a second on each receiver, takes RX1's phase off
RX2's, and shows the result live in a window. Moving a cable changes its electrical length,
which turns the phase: at 1.5 GHz, 1 mrad is 32 µm of path.

Everything is in one short file, [`tone_phase.py`](tone_phase.py).

## The Setup

```mermaid
flowchart LR
    subgraph tx["ZeSDR board: transmitters"]
        tx1["TX1<br/>the chip's tone, -40 dB"]
        tx2["TX2<br/>silent, -89.75 dB"]
    end
    subgraph split["RF-Splitter"]
        direction LR
        sin(["IN"])
        sout1(["OUT 1"])
        sout2(["OUT 2"])
        sin --- sout1
        sin --- sout2
    end
    subgraph rx["ZeSDR board: receivers"]
        rx1["RX1"]
        rx2["RX2"]
    end
    tx1 --> sin
    sout1 -- "short cable, still" --> rx1
    sout2 -- "long cable, the one you move" --> rx2
```

Both receivers get the same tone from the same transmitter, so everything that turns the tone
before the splitter, and the chip's own oscillators, turns both phases alike and cancels in their
difference. What is left is the difference between the two cables after the splitter: the long
cable's movement.

## What you need

- A ZeSDR board (written on a PlutoSky R2) with **TX1 into a splitter**, the splitter's outputs
  cabled to **RX1** (a short cable, kept still) and **RX2** (the long cable you move). TX2 stays
  unconnected and is turned down to its lowest gain. The transmitter stays at -40 dB, safe for
  the receivers even without an attenuator; the splitter takes another 3 dB or more off each
  side.
- The examples' environment (`make venv`, which installs pyqtgraph and Qt) and a screen for
  the window. No jumbo frames are needed: the downmixed streams are small.

## How it works

```mermaid
flowchart LR
    chip["the chip's tone<br/>120 kHz, TX1"] --> split["RF-Splitter"]
    split --> c1["short cable → RX1"]
    split --> c2["long cable → RX2"]
    c1 --> d1["downmixer on the board<br/>to 0 Hz, ÷ 32"]
    c2 --> d2["downmixer on the board<br/>to 0 Hz, ÷ 32"]
    d1 --> avg["mean of 120 samples:<br/>1000 a second"]
    d2 --> avg
    avg --> diff["angle(h2 · conj(h1)),<br/>unwrapped"]
    diff --> live[("live window,<br/>the last 3 s")]
```

1. **The tone.** `radio.tone(1, 6, channels=1)` has the chip play a tone at 1/32 of the sample
   rate (120 kHz at 3.84 MSPS), 6 dB below full scale, on TX1 alone.
2. **The levels.** A short look at the raw samples sets each receiver's gain so that its peaks
   reach 80 % of full scale; then TX2 is turned down to its lowest gain, -89.75 dB.
3. **The downmixers.** Two of the board's downmixers, one per receiver, move the tone to 0 Hz
   (its frequency is exactly 32 of their steps of rate / 1024), filter it and decimate by 32:
   120 000 samples a second each, about 8 Mbit/s for both. A sample is now the tone's amplitude
   and phase.
4. **Decimating further.** The mean of every 120 samples is one measurement: 1000 a second,
   enough for movements up to 500 Hz, with √120 = 11 times less random noise than one sample.
5. **The correction.** Both receivers get the same tone and share the chip's oscillators, whose
   own noise turns both phases alike. `angle(h2 · conj(h1))`, the long cable's phase minus the
   short one's, cancels it.
6. **The window.** The phase, unwrapped and counted from its first value, over the last 3
   seconds (`SHOWN`): a 10 ms mean, with a translucent band from its lowest to its highest measurement,
   in mrad on the left and as micrometres of path on the right. At the top right: the
   throughput in Mbit/s, the chip's sample rate and the downmixed rate on each receiver, and
   the data received so far in GB. It is drawn by pyqtgraph on Qt, in a dark scheme, and stays
   quick at any size, full screen included.

## Running it

```sh
python3 examples/tone-phase/tone_phase.py --board zesdr-XXXX.local
```

A window opens; move the long cable and watch the phase. Close the window or press Ctrl-C to stop.
`--output examples/tone-phase/recordings/run.png` also saves a chart of the whole run at the
end (a new file).

A run on a PlutoSky R2 on 2026-12-12, the splitter's long cable pinched and bent by hand:

```text
RX1 16 dB, RX2 20 dB: peaks 77 % and 82 %
live: move the long cable; close the window or press Ctrl-C to stop
71348 measurements, 0 gaps in the stream
chart: examples/tone-phase/recordings/splitter_live.png
```

The movements spanned 17 mrad (about 550 µm of path). With the cable still, a 10 s recording
on the same set-up measured, as rms over 1 s windows with the slow drift taken out:

| | phase | path |
|---|---|---|
| RX1 alone | 1.05 mrad | 33 µm |
| RX2 alone | 1.00 mrad | 32 µm |
| **RX2 − RX1** | **0.066 mrad** | **2.1 µm** |

The two receivers' phases move together almost exactly (coherence 0.997 to 0.999 from 0.5 to
500 Hz), so their difference has about 15 times less noise than either alone.

## Good to know

- **Ctrl-C** is caught by the window and ends the run cleanly, so the radio is given back at
  once. A program killed instead holds the radio's lease until the board notices, and the next
  run waits for it ("Waiting for the radio's lease").
- **The first 0.1 s** is left out while the downmixers' filters settle.
- **Faster vibration:** the downmixers deliver 120 000 samples a second; a smaller `AVERAGE`
  measures more often, up to that, for vibration above 500 Hz.
