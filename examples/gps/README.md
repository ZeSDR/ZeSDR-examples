# gps: GPS satellites found in the noise, followed and made anew

A GPS receiver's first three steps, on the sky as it comes. An antenna on RX1 hears every GPS
satellite in view at once, all on the same frequency and 20 dB below the receiver's own noise.
The sky arrives as a stream of 1 ms frames, which each step listens to while it needs them:

1. **Acquisition** takes 100 ms and finds which satellites are there, by brute force.
2. **Tracking** locks onto each one and follows it frame by frame, its code and its carrier's
   frequency, until all are locked. What it hands on is each satellite's FLL output: its
   Doppler to about a hertz, its carrier phase, its code phase and code rate.
3. **Re-creation** makes each locked satellite anew from that FLL output alone: 40 ms of one data
   bit 0 and one data bit 1. Step 1 finds each satellite in it where its FLL output puts it,
   which proves what the tracking found.

`run.py` runs the three steps and is the file to start reading. Each step is a file of its own,
holding only what is new in that step. A session can be recorded and replayed later, at the
same pace, as if it came from the board.

## The Setup

```mermaid
flowchart LR
    sky(["GPS satellites<br/>L1, 1575.42 MHz"])
    antenna["Active GPS antenna<br/>powered, with a view of the sky"]
    subgraph board["ZeSDR board"]
        rx1["RX1<br/>4.096 MSPS, 40 dB"]
        tx["TX1, TX2<br/>off: nothing is sent"]
    end
    sky -. "radio" .-> antenna
    antenna -- "cable" --> rx1
```

## What you need

- A ZeSDR board with RX1 free. Nothing is transmitted: a carrier on L1 would jam this receiver
  and every other.
- An active GPS antenna (one with its own amplifier) where it sees the sky: outdoors, or at a
  window. Power it the way your board or a bias tee supplies it.
- Ethernet's normal 1500-byte frames: the stream is 16 MB a second.

## How it works

```mermaid
flowchart TB
    board["ZeSDR board, RX1<br/>or a recording, replayed"]
    stream["common/stream.py: Stream<br/>a thread of its own: 1 ms frames,<br/>each with its sample counter"]
    run["run.py<br/>opens the sky, runs the steps in turn"]
    step1["step1_acquisition.py: Acquisition<br/>listens for 100 ms, then searches<br/>every code x Doppler x code phase"]
    step2["step2_tracking.py: Tracking<br/>listens frame by frame, all satellites at once,<br/>until all are locked"]
    step3["step3_replica.py: Replica<br/>40 ms made anew from the FLL output"]
    board --> stream -- "hooks: hook(counter, frame)" --> step1 & step2
    run --> step1 -- "Peaks, and the counter searched" --> step2
    step2 -- "FLL output" --> step3 -- "searched by step 1" --> step1
```

- **[`run.py`](run.py)** is the only program. It opens the sky (live or replayed) and runs the
  steps in turn, each under a short comment that gives its intention and its outcome.
- **[`config.py`](config.py)** holds every number: GPS's own (L1, the chip rate), the radio's,
  and each step's settings.
- **[`../../common/stream.py`](../../common/stream.py)**, `Stream`, brings the sky:
  - A thread of its own receives RX1's packets all the time and cuts them into 1 ms frames
    (4096 samples) that line up with the board's sample counter.
  - As soon as a frame is complete, it goes to every hook subscribed, with the counter of its
    first sample. A lost packet leaves zeros in its place, so every sample keeps its instant.
  - It records the frames to `PREFIX-COUNTER.cs16` (`--record`), the samples' own 12-bit
    values as 16-bit I and Q, nothing else. It replays such a file (`--replay`) at the pace of
    the sample rate.
- **[`helpers.py`](helpers.py)** holds GPS's building blocks:
  - the C/A codes, from IS-GPS-200's two shift registers;
  - a code laid out at the receiver's samples, at any code phase and rate;
  - the carrier.
- **Each step subscribes a hook while it needs samples, and unsubscribes when it is done.** A
  hook only collects or does a frame's worth of work: it runs on the stream's thread, and the
  hooks of a frame must take less than a millisecond.
- **[`step1_acquisition.py`](step1_acquisition.py)**:
  - Its hook collects 100 frames and lets go.
  - The search then runs in the program's own thread while the stream keeps receiving. Each
    1 ms frame is mixed down to 57 Doppler bins (−7 to +7 kHz in 250 Hz steps) and transformed
    once.
  - Each of the 32 codes' spectra multiplies that, and the inverse FFT gives the correlation
    at all 4096 code phases. Its power, added over 100 frames, peaks where a satellite is, and
    a peak 2.5 times the next highest in its row is a satellite.
- **[`step2_tracking.py`](step2_tracking.py)**: its hook takes up each satellite found where the
  search left it, carrying the code phase on over the time the search took. Every frame, for
  all satellites at once:
  - **The loops:** three sums, early, prompt and late; a code loop keeping the code lined up;
    and a frequency loop keeping the carrier's frequency. The frequency loop holds the
    frequency, not the phase, which this example does not need.
  - **Doppler and lock:** the Doppler is the median of the loop's frequencies over the last
    300 ms. Their median distance from it, the spread, tells a lock: a few hertz for a
    satellite, at least 18 Hz for a loop chasing noise over that time. Under 10 Hz, the
    satellite counts as locked.
  - **The hand-over:** once all are locked (after at least 500 ms), or after 3 s at most, it
    lets go and hands on each locked satellite's FLL output.
  - **Speed:** about 0.6 ms a frame for 12 satellites.
- **[`step3_replica.py`](step3_replica.py)**: each locked satellite made anew from its FLL output
  alone, for 40 ms: its amplitude × the data bit × the carrier at its frequency and phase × the
  code at its code phase and rate. The bit is 0 (+1) for 20 ms, then 1 (−1) for 20 ms. Step 1
  searches those 40 ms, and must find each satellite at the code phase (within a sample) and
  Doppler (within a bin) its FLL output gives, and no other satellite.

The method is that of gnss-acq (bare-metal-gps), a teaching tool by the same author.

## Running it

With the environment active ([setting up](../../README.md#setting-up)):

```sh
python3 examples/gps/run.py --board zesdr-XXXX.local --record examples/gps/recordings/sky
python3 examples/gps/run.py --replay examples/gps/recordings/sky-COUNTER.cs16
```

`--record` writes the session to `PREFIX-COUNTER.cs16` (16 MB a second), COUNTER the first frame's
sample counter. `--replay` plays such a file in place of the board, at the same pace, so the
steps see it as they saw the sky. `--seconds N` stops after N seconds.

It prints:
- the sky's levels;
- step 1's table of satellites, with their Doppler, code phase, metric and SNR;
- step 2's table of their tracked Doppler, its spread and whether that makes them locked, and
  their C/N0;
- step 3's table of each satellite's code phase and Doppler from its FLL output and from step 1's
  search of the 40 ms made anew;
- the stream's figures: frames, packets lost, the slowest frame's hooks, the recording.

A run takes about 9 s live: about 1 s to set the radio up, 100 ms of sky and a 1 s search,
500 ms of tracking or more, then step 3's search.

On the board, with an antenna at a window:

```text
Step 1, acquisition: which satellites are there?
the sky from counter 258048: noise 0.8 % of full scale rms, peak 3 %
12 of 32 satellites cross the threshold (2.5):
    PRN   Doppler (Hz)   code phase (chips)   metric   SNR (dB)
    G03          -2250                933.3     19.9       15.2
    G04           +750                461.5     21.4       15.6
    G06           -250                335.4      4.0        8.5
    G07          +1250                228.8     27.0       16.5
    G08          +3250                787.5      8.4       11.3
    G09          +2500                308.4     26.2       16.8
    G11          +1000                785.5      3.2        7.3
    G14          +4500                249.8      6.2       10.4
    G16          -2000                259.2     12.0       13.0
    G21          +4250                709.3      4.0        7.9
    G27          +2000                690.8      4.1        8.3
    G30          +2750                689.6      7.6       10.9
the others: metric 1.33 at most (G15)

Step 2, tracking: each one followed, frame by frame, until all are locked
    PRN   Doppler (Hz): acquired -> tracked   spread (Hz)   locked   C/N0 (dB-Hz)
    G03                    -2250 -> -2313.5           0.7      yes           46.0
    G04                     +750 ->  +778.5           0.7      yes           44.3
    G06                     -250 ->  -216.6           1.9      yes           37.9
    G07                    +1250 -> +1289.8           0.6      yes           45.8
    G08                    +3250 -> +3164.0           1.3      yes           41.4
    G09                    +2500 -> +2424.9           0.8      yes           45.4
    G11                    +1000 ->  +960.5           2.4      yes           36.5
    G14                    +4500 -> +4475.8           1.4      yes           40.8
    G16                    -2000 -> -1895.8           1.2      yes           41.4
    G21                    +4250 -> +4372.2           1.8      yes           38.4
    G27                    +2000 -> +2006.4           2.3      yes           38.3
    G30                    +2750 -> +2628.4           1.1      yes           42.1
tracked for 500 ms; 12 of 12 locked

Step 3, re-creation: each locked one made anew from its FLL output, searched by step 1
    PRN   code phase (samples): FLL / step 1   Doppler (Hz): FLL / step 1   metric   same
    G03                         3750 /   3751              -2313.5 /  -2250     39.6   yes
    G04                         1844 /   1844               +778.5 /   +750     56.5   yes
    G06                         1344 /   1344               -216.6 /   -250     14.2   yes
    G07                          908 /    908              +1289.8 /  +1250     51.7   yes
    G08                         3134 /   3134              +3164.0 /  +3250     28.7   yes
    G09                         1221 /   1220              +2424.9 /  +2500     79.1   yes
    G11                         3139 /   3139               +960.5 /  +1000      5.0   yes
    G14                          974 /    973              +4475.8 /  +4500     20.1   yes
    G16                         1049 /   1049              -1895.8 /  -2000     37.7   yes
    G21                         2814 /   2814              +4372.2 /  +4250     10.3   yes
    G27                         2754 /   2754              +2006.4 /  +2000     13.5   yes
    G30                         2746 /   2746              +2628.4 /  +2750     19.6   yes
step 1 finds every satellite where its FLL output puts it, and no other

the stream: 3232 frames (3.232 s), 0 packets lost, hooks at most 0.85 ms a frame, recorded to examples/gps/recordings/sky-window-8192.cs16
```

How to read it:
- **Step 1's code phases are those of its 100 ms.** Step 3's are those of the 40 ms after the
  last tracked frame, more than a second later, by which time each code has moved on.
- **Step 2's tracked Doppler differs from step 1's by up to 125 Hz**, the half of a 250 Hz bin
  that acquisition cannot see, plus the Doppler's own drift.
- **In step 3, a weak satellite's metric may stay low** (G11's here) while it is found exactly
  where it should be. In a sky without noise, the stronger satellites' codes leaking in limit a
  weak one's search. Where it is found is the proof.
- **The slowest frame's hooks may take more than a millisecond now and then.** The socket's
  buffer holds the packets meanwhile, and none is lost as long as the hooks keep up on average.

## Good to know

- **The Doppler includes the board's oscillator:** an error of 1 ppm moves every satellite by
  1.6 kHz. Tracking follows it like any Doppler, and the code loop takes it into account
  because the code and the carrier come from the same clock.
- **Weak satellites near the threshold** come and go from one run to the next, and between a
  run and its replay: frames pass while a step gets ready, so a replay's search may start a few
  frames earlier or later. More gain (`--gain`), a better view of the sky or a longer search help.
