# The Anatomy of a Coherent GPS Jammer

This example is one of those presented in the #40C3 talk
[Bare-metal GPS: Hello, satellite!](https://events.ccc.de/congress/2026/hub/en/event/40c3-3162-bare-metal-gps-hello-satellite-learning-signal-processing-in-python-all-the-way-down-to-the-fpga/).

A GPS receiver's first three steps, on the sky as it comes, and three more that send what it
found as a test signal and check its timing. An antenna on RX1 hears every GPS satellite in
view at once. They all share one frequency, and at the antenna their signal lies 14.6 dB under
the noise. The sky arrives as a stream of 1 ms frames, and each step listens to it while it
needs samples.

0. **The loop's delay from TX1 to RX2.** This step runs only with `--transmit`. It sends sinc
   pulses on TX1, hears them back on RX2 and measures the delay between them, to a hundredth of
   a sample. If no pulse is heard clearly, the run stops here.
1. **Acquisition finds the satellites.** It takes 100 ms of sky and finds which satellites are
   there, by brute force.
2. **Tracking finds each Doppler to a hertz.** It locks onto each satellite and follows its code
   and its carrier's frequency frame by frame, until all are locked. Then it hands on each
   satellite's FLL output. That's its Doppler to about a hertz, its carrier phase, its code
   phase and code rate, and its amplitude.
3. **Re-creating the sky.** This step makes each locked satellite anew from the FLL output
   alone, 40 ms of one data bit 0 and one data bit 1. Step 1 must find each satellite in it
   where the FLL output puts it, and that proves what the tracking found.
4. **Transmission on the board's clock.** This step runs only with `--transmit SECONDS`. It
   sends the re-created sky on TX1 for that many seconds, 20 say, in 40 ms chunks without a
   seam. Each chunk plays from a sample counter of the board's and is sent step 0's delay early.
   TX1 goes by cable to RX2 ([the bench](#the-bench)), and RX1 and RX2 are
   kept in memory meanwhile.
5. **Comparison finds every satellite on time.** With the board let go, this step takes its time
   over what was kept. It holds RX2, the synthetic sky heard back, against what was sent and
   against RX1, the real sky. Every satellite must arrive where step 2 has it once step 0's delay
   is undone, all of them alike. That proves the timing.

[`run.py`](run.py) runs the steps and is the file to start reading. Each step is a file of its
own that holds only what is new in that step, and its header explains the method in full. A
session can be recorded and replayed later at the same pace, as if it came from the board.

## The antenna on RX1

```mermaid
flowchart LR
    sky(["GPS satellites<br/>L1, 1575.42 MHz"])
    antenna["Active GPS antenna<br/>powered, with a view of the sky"]
    subgraph board["ZeSDR board"]
        rx1["RX1<br/>4.096 MSPS, 40 dB"]
        tx["TX1<br/>off, unless --transmit:<br/>see the bench"]
    end
    sky -. "radio" .-> antenna
    antenna -- "cable" --> rx1
```

## The bench

Steps 0, 4 and 5 run on this bench. One board hears its own TX1 on RX2, on the same clock,
LO and sample counter as RX1.

```mermaid
flowchart LR
    term["50 Ω terminator<br/>on TX2, for safety"]
    att["attenuator<br/>cable only, never an antenna"]
    ant(["GNSS antenna<br/>active, sky view"])
    psu(["5 V supply"])
    subgraph bt["Bias tee"]
        bt_dc["RF+DC"]
        bt_rf["RF"]
    end
    subgraph r2["PlutoSky R2 SDR running ZeSDR stack"]
        tx2["TX2"]
        rx2["RX2"]
        rx1["RX1"]
        tx1["TX1"]
        chip["AD936x in 2R2T<br/>one clock, one LO,<br/>one sample counter"]
    end
    term --- tx2
    att ----->|"cable"| rx2
    ant ---|"coax: RF + DC"| bt_dc
    psu -->|"DC in"| bt_dc
    bt_dc --- bt_rf
    bt_rf -->|"coax: RF"| rx1
    att ------|"cable"| tx1
    tx2 ---|"muted: zeros, lowest gain"| chip
    rx2 ---|"the synthetic sky, heard back"| chip
    rx1 ---|"the real sky"| chip
    tx1 ---|"step 4: the synthetic sky"| chip
    %% Not drawn: they only keep the ports in the board's order, top to bottom
    %% TX2, RX2, RX1, TX1, the antenna's side inside the attenuator's two
    %% cables and the terminator level with TX2, so that no line crosses
    %% another and none bends needlessly.
    att ~~~ psu
    att ~~~~~ rx1
    tx2 ~~~ chip
```

- **TX1 goes through an attenuator to RX2.** It never reaches an antenna. Sent into the air, a
  test signal on L1 would jam or fool every GPS receiver near. It uses the satellites' codes,
  so for a single satellite it has an advantage of up to 30 dB (1000 ×) over a noise or
  sweeping jammer of the same power.
- **The ports run TX2, RX2, RX1, TX1 from top to bottom.** The attenuator's cable from TX1 back
  to RX2 goes around the antenna's cable to RX1.
- **About 10 dB of attenuation is enough.** Through the 10 dB here, TX1 at its lowest gain,
  −89.75 dB, gives RX2 the satellites about as strong as RX1 hears them from the sky. Through
  13 dB, set `TX_GAIN` 3 dB higher, to −86.75 dB. The attenuator also guards RX2 against a
  `TX_GAIN` set too high.
- **TX2 is terminated in 50 Ω.** It's muted twice over. Every packet sent carries zeros for it,
  and its gain is at the lowest.
- **RX1 hears the real sky.** The active antenna gets its 5 V through a bias tee. The tee's
  RF + DC side faces the antenna, and its RF side goes on to RX1, so no DC reaches the board.
- **The gateware keeps TX1, RX1 and RX2 coherent.** All three run on one clock, one LO and one
  sample counter, so RX2 can be held against what TX1 sent, sample for sample.

## What you need

- **A ZeSDR board with RX1 free.** Steps 0, 4 and 5 also need RX2, TX1 and TX2, wired as
  [the bench](#the-bench) shows. Nothing is transmitted unless `--transmit`
  is given.
- **An active GPS antenna where it sees the sky.** An active antenna has its own amplifier. Put
  it outdoors or at a window, and power it the way your board or a bias tee supplies it.
- **For the bench, an attenuator, a terminator and two cables.** The attenuator should have
  10 dB or a little more (10 dB here). You also need a 50 Ω terminator and two SMA cables.
- **Ethernet's normal 1500-byte frames will do.** The stream is 16 MB a second, and 32 MB with
  RX2.
- **With `--transmit`, you need memory for RX1 and RX2 of the whole run.** That's 32 MB a
  second, about 1.3 GB for `--transmit 20`.

## How it works

```mermaid
flowchart TB
    board["ZeSDR board, RX1 (and RX2)<br/>or a recording, replayed"]
    stream["common/stream.py: Stream<br/>a thread of its own: 1 ms frames,<br/>each with its sample counter"]
    memory["common/stream.py: Memory<br/>RX1 and RX2 of the whole run,<br/>kept in memory (--transmit)"]
    step0["step0_loop_delay.py: LoopDelay<br/>sinc pulses on TX1, heard on RX2:<br/>the loop's delay"]
    step1["step1_acquisition.py: Acquisition<br/>listens for 100 ms, then searches<br/>every code x Doppler x code phase"]
    step2["step2_tracking.py: Tracking<br/>listens frame by frame, all satellites at once,<br/>until all are locked"]
    step3["step3_replica.py: Replica<br/>40 ms made anew from the FLL output"]
    step4["step4_transmit.py: Transmitter<br/>SECONDS of 40 ms chunks on TX1,<br/>timed to the counter"]
    step5["step5_compare.py: Comparison<br/>offline: RX2 against what was sent and RX1,<br/>by steps 1 and 2 once more"]
    board --> stream -- "hooks: hook(counter, frame)" --> step0 & step1 & step2 & step4 & memory
    step0 -- "the delay" --> step4
    step1 -- "Peaks, and the counter searched" --> step2
    step2 -- "FLL output" --> step3 -- "searched by step 1" --> step1
    step2 -- "FLL output" --> step4 -- "Stream.transmit(chunk, counter)" --> stream
    memory -- "Capture: a view of its frames" --> step5
```

- **[`run.py`](run.py) is the only program.** It opens the sky, live or replayed, and runs the
  steps in turn. A short comment above each step gives its intention and its outcome.
- **[`config.py`](config.py) contains the test configuration.** That's GPS's own (L1, the chip
  rate), the radio's and each step's settings.
- **[`helpers.py`](helpers.py) holds GPS's building blocks.** They are the C/A codes, from
  IS-GPS-200's two shift registers, a code laid out at the receiver's samples at any code phase
  and rate, and the carrier.
- **[`../../common/stream.py`](../../common/stream.py) brings the sky.** A thread of its own
  receives the packets of RX1 all the time, of RX1 and RX2 with `--transmit`, 128 sample sets a
  packet. It cuts them into 1 ms frames that line up with the board's sample counter. Each frame
  goes to every hook subscribed as soon as it's complete, with the counter of its first sample.
  A lost packet leaves zeros in its place, so every sample keeps its instant. The stream also
  records and replays `.cs16` files, and with `--transmit` it sends samples on TX1 to play from
  a given counter.
- **Each step subscribes a hook while it needs samples, and unsubscribes when it's done.** A
  hook only collects or does a frame's worth of work. It runs on the stream's thread, and the
  hooks of a frame must take less than a millisecond. The heavy work, step 1's search and
  step 5, runs in the program's own thread.
- **[`step0_loop_delay.py`](step0_loop_delay.py) sends 100 sinc pulses.** A sinc is a
  band-limited impulse. Each pulse spans a frame and is mixed up so that its band lies wholly
  above DC, away from the board's DC offset and its I/Q image. The correlation's peak gives the
  whole samples, and the slope of the cross-spectrum's phase gives the fraction. The delay is
  the truncated mean of 20 batches.
- **[`step1_acquisition.py`](step1_acquisition.py) searches by brute force.** Each 1 ms frame is
  mixed down to 57 Doppler bins of 250 Hz, from −7 to +7 kHz. Each of the 32 codes is correlated
  at all 4096 code phases at once, by FFT. The power adds up over 100 frames, so a data bit's
  flip can't cancel the sum. A peak 2.5 times the next highest in its row is a satellite.
- **[`step2_tracking.py`](step2_tracking.py) runs every millisecond for all satellites at
  once.** Each satellite has a row, and a frame takes about 0.6 ms for 12. The early, prompt and
  late sums feed two loops. The code loop moves the code towards the stronger of early and late,
  and the frequency loop turns the angle between two prompts into a frequency error. A satellite
  is locked when its frequency stays within 10 Hz over 300 ms. Once all are locked, or after
  3 s, the step hands on.
- **[`step3_replica.py`](step3_replica.py) makes each locked satellite of four factors.** It's
  the amplitude times the data bit times the carrier times the code, from the FLL output alone.
  The code is laid out at the samples, about 4.004 of them a chip, and nothing is resampled.
  Step 1 then searches the result.
- **[`step4_transmit.py`](step4_transmit.py) sends the same sky in 40 ms chunks.** They follow
  each other from 100 ms (`TX_BEFORE`) after the start. Each is sent once the latest frame is
  20 ms (`TX_MARGIN`) before its start. Every satellite's carrier and code run on without a seam
  from chunk to chunk, and the only sign changes are the data bits'. Each satellite goes out at
  its amplitude on RX1 times `TX_SCALE`. The chips stay rectangular, as a satellite sends them,
  and the board's transmit filters band-limit them.
- **[`step5_compare.py`](step5_compare.py) runs with the stream, the receiver and the
  transmitter off.** So it's in no hurry. Step 1 searches RX2 before, at the start of and after
  the chunks. Then step 1 runs once more on RX1 and on RX2, and step 2's loops follow them
  through all their frames (`Tracking.follow()`). Each satellite is compared a second at a time,
  and all of them are printed as one table.

The method is that of gnss-acq (bare-metal-gps), a teaching tool by the same author.

## Running it

With the environment active ([setting up](../../README.md#setting-up)):

```sh
python3 examples/gps/run.py --board zesdr-XXXX.local --record examples/gps/recordings/sky
python3 examples/gps/run.py --replay examples/gps/recordings/sky-COUNTER.cs16
python3 examples/gps/run.py --board zesdr-XXXX.local --transmit 20 --record examples/gps/recordings/bench
python3 examples/gps/run.py --replay examples/gps/recordings/bench-COUNTER-rx12.cs16 --transmit 20
```

- **`--record PREFIX` writes the session to `PREFIX-COUNTER.cs16`.** That's 16 MB a second of
  16-bit I and Q, little-endian, at 4.096 MSPS, and COUNTER is the first frame's sample counter.
  The file is opened first, as `PREFIX.part`, before the board is touched, so a path that can't
  be written fails at once. It's renamed once the run is done, over a recording of that name
  already there, and removed if the run never got a frame. A PREFIX that ends in `.cs16` loses
  it.
- **`--replay FILE` plays such a file in place of the board.** It plays at the same pace, so the
  steps see it as they saw the sky.
- **`--transmit SECONDS` adds steps 0, 4 and 5, and step 4 sends for SECONDS.** Use it on
  [the bench](#the-bench) only. **TX1 goes by cable, through the
  attenuator, to RX2, and never to an antenna.** The gains are config.py's. RX1 is at `GAIN` and
  RX2 at `GAIN_RX2`, both 40 dB and set by hand, with no automatic gain control. TX1 is at
  `TX_GAIN`, −89.75 dB for the bench's 10 dB, and it's refused above −40 dB.
- **`--force` lets `TX_GAIN` go above −40 dB, up to 0 dB.** It says so when it does. Use it only
  by cable, with enough attenuation between TX1 and RX2 that RX2 stays below its +2.5 dBm. At
  0 dB TX1 may put up to about +28 dBm on the cable. Even then, see
  [TX1 heard on RX1](#good-to-know).
- **With `--record`, RX1 and RX2 of the whole run are written too.** They're kept in memory and
  written once the board is let go, to `PREFIX-COUNTER-rx12.cs16`. That's 32 MB a second, each
  instant RX1's I and Q, then RX2's. RX2 holds only noise until step 4 starts, apart from step
  0's pulses in its first half second. Beside it, `PREFIX-COUNTER-rx12.json` holds what step 4
  sent. That's the first chunk's counter, the chunks, step 2's FLL output and its counter, and
  the samples sent early.
- **`--replay` of such a recording with `--transmit` sends nothing and leaves step 0 out.** Step
  4 keeps the recording to its end and finds the chunks on RX2 by its level. With the `.json`
  beside it, step 5 compares RX2 with what was sent, as on the board, and step 4 says whether
  RX2's level puts the chunks where the `.json` does. Without one, step 5 compares RX2 with RX1
  alone. SECONDS isn't used.

A run takes about 9 s live without `--transmit`. Setting the radio up takes about 1 s, then come
100 ms of sky and a 1 s search, 500 ms of tracking or more, and step 3's search. `--transmit 20`
adds the 20 s of step 4 and about half a minute of step 5.

This is a run on the bench with `--transmit 20`, on a PlutoSky R2 on 2026-12-13. It went
through 13 dB, with `TX_GAIN` at −86.75 dB.

```text
Step 0, the loop's delay: sinc pulses on TX1, heard back on RX2
TX1 -> RX2: 38.061 samples (9292 ns), +- 0.021, from 100 pulses (the peak 23 times the rms)
the board played 0 of the pulses' packets late

Step 1, acquisition: which satellites are there?
the sky from counter 2347008: noise 1.2 % of full scale rms, peak 4 %
14 of 32 satellites cross the threshold (2.5):
    PRN   Doppler (Hz)   code phase (chips)   metric   SNR (dB)
    G05          +3500                 40.7      5.8        9.8
    G06           -500                429.3     26.0       16.6
    G11          +2000                237.0     31.6       17.3
    G12          +2750                124.1     23.7       16.2
    G13          +3250                368.1     13.9       13.5
    G14          -1250                943.3      3.4        7.7
    G15          -1000                203.8      5.4        9.5
    G17          -1500                687.8      3.5        8.6
    G19          -1250                889.6     14.6       14.0
    G20          -1000                906.1      3.2        7.1
    G21          +3250                  1.0      6.0       10.1
    G22           -500                796.0      6.7       10.9
    G24           +250                420.6     34.0       17.7
    G25          +3750                434.8      2.6        6.3
the others: metric 2.06 at most (G29)

Step 2, tracking: each one followed, frame by frame, until all are locked
    PRN   Doppler (Hz): acquired -> tracked   spread (Hz)   locked   C/N0 (dB-Hz)
    G05                    +3500 -> +3423.4           1.5      yes           40.8
    G06                     -500 ->  -414.7           0.6      yes           45.1
    G11                    +2000 -> +1922.9           0.6      yes           46.0
    G12                    +2750 -> +2870.5           0.8      yes           47.1
    G13                    +3250 -> +3319.6           1.3      yes           42.6
    G14                    -1250 -> -1333.1           1.9      yes           37.5
    G15                    -1000 ->  -907.1           1.5      yes           38.6
    G17                    -1500 -> -1468.8           2.0      yes           36.5
    G19                    -1250 -> -1209.3           1.0      yes           43.6
    G20                    -1000 ->  -962.9           5.0      yes           35.6
    G21                    +3250 -> +3298.0           1.4      yes           40.5
    G22                     -500 ->  -563.5           1.2      yes           41.7
    G24                     +250 ->  +300.9           0.6      yes           45.6
    G25                    +3750 -> +3828.2           3.1      yes           35.5
tracked for 500 ms; 14 of 14 locked

Step 3, re-creation: each locked one made anew from its FLL output, searched by step 1
    PRN   code phase (samples): FLL / step 1   Doppler (Hz): FLL / step 1   metric   same
    G05                          145 /    144              +3423.4 /  +3500     12.2   yes
    G06                         1721 /   1721               -414.7 /   -500     59.4   yes
    G11                          938 /    938              +1922.9 /  +2000     64.0   yes
    G12                          482 /    482              +2870.5 /  +2750     49.5   yes
    G13                         1456 /   1456              +3319.6 /  +3250     34.2   yes
    G14                         3784 /   3784              -1333.1 /  -1250      8.9   yes
    G15                          821 /    821               -907.1 /  -1000     10.1   yes
    G17                         2762 /   2762              -1468.8 /  -1500      7.7   yes
    G19                         3569 /   3569              -1209.3 /  -1250     30.1   yes
    G20                         3633 /   3633               -962.9 /  -1000      4.2   yes
    G21                         4082 /   4082              +3298.0 /  +3250     11.0   yes
    G22                         3190 /   3190               -563.5 /   -500     18.6   yes
    G24                         1682 /   1682               +300.9 /   +250     68.6   yes
    G25                         1721 /   1721              +3828.2 /  +3750      4.6   yes
step 1 finds every satellite where its FLL output puts it, and no other

Step 4, transmission: the 14 locked ones on TX1 at -86.75 dB, for 20 s, 38.061 samples early, RX1 and RX2 captured
      500 chunks sent, the latest from counter 96141312, lead at least 19.0 ms, built in at most 28.0 ms, ring 65153 KB free

RX1 and RX2 of the whole run, 23.607 s, recorded to examples/gps/recordings/bench-13db-20480-rx12.cs16
what was sent, to examples/gps/recordings/bench-13db-20480-rx12.json

the stream: 23608 frames (23.608 s), 0 packets lost, hooks at most 0.96 ms a frame
the board's transmitter: {'tx_packets': 646400, 'tx_late': 0, 'tx_overflow': 0, 'tx_unknown': 0, 'tx_flushed': 0, 'tx_fault': 0}

Step 5, comparison: RX2, the synthetic sky heard back, against what was sent and RX1
is the synthetic sky on RX2, and only while it was sent?
    before the first chunk       level  0.25 % rms    0 found
    the first 100 ms of chunks   level  0.50 % rms   14 found G05 G06 G11 G12 G13 G14 G15 G17 G19 G20 G21 G22 G24 G25
    after the last chunk         level  0.24 % rms    0 found
each channel followed through the chunks, offline:
    RX1: 12 satellites followed for 20000 ms
    RX2: 14 satellites followed for 20000 ms

    PRN   sent (Hz)   RX2 (Hz)   RX1 (Hz)   RX2 late (samples)   spread   RX1-RX2 1st s   last s   RX2/RX1 (dB)     bit edges
    G05     +3423.4    +3423.4    +3426.9               -0.088    0.012          -0.193    0.040           +0.4     999/999 at +0 ms
    G06      -414.7     -414.7     -421.4               -0.088    0.009          -0.085   -0.386           +0.0     999/999 at +0 ms
    G11     +1922.9    +1922.9    +1916.2               -0.089    0.005          -0.058   -0.406           -0.0     999/999 at +0 ms
    G12     +2870.5    +2870.5    +2869.4               -0.089    0.012          -0.065   -0.126           -0.1     999/999 at +0 ms
    G13     +3319.6    +3319.6    +3318.7               -0.088    0.004          -0.103   -0.158           -0.1     999/999 at +0 ms
    G14     -1333.1    -1333.1    -1334.8               -0.087    0.019          -0.046   -0.095           +0.7     999/999 at +0 ms
    G15      -907.1     -907.1     -904.1               -0.088    0.008          -0.108    0.044           -0.0     999/999 at +0 ms
    G17     -1468.8    -1468.7    -1466.9               -0.089    0.014          -0.096   -0.016           +0.4     999/999 at +0 ms
    G19     -1209.3    -1209.3    -1209.6               -0.088    0.004          -0.086   -0.102           +0.1     999/999 at +0 ms
    G20      -962.9     -962.9          -               -0.088    0.037               -        -              -     999/999 at +0 ms
    G21     +3298.0    +3298.0    +3299.2               -0.086    0.019           0.076    0.048           +0.2     999/999 at +0 ms
    G22      -563.5     -563.5     -565.2               -0.088    0.006          -0.027   -0.108           +0.0     999/999 at +0 ms
    G24      +300.9     +300.9     +294.0               -0.087    0.016          -0.093   -0.432           +0.1     999/999 at +0 ms
    G25     +3828.2    +3828.3          -               -0.090    0.022               -        -              -     999/999 at +0 ms

RX2 late: -0.088 samples (-21.5 ns), every satellite and second within 0.019 samples of it; sent 38.061 samples early, so the delay TX1 -> RX2 is 37.973 samples
RX2 hears the satellites +0.1 dB as strong as RX1 (median; -0.1 to +0.7 dB)
```

Without `--transmit` the run ends after step 3, with the stream's line. Replayed with
`--transmit 20`, and with the `.json` the run wrote beside it, the same recording gives this
step 4

```text
Step 4, transmission: replayed, nothing sent; the recording to its end, the chunks found on RX2
    the chunks found on RX2: 20000 ms from counter 14385152, 6.4 dB above its noise
    what was sent, from the recording's .json: 500 chunks, 20000 ms from counter 14385152, where RX2's level has them
```

and step 5 gives the same table as the run's, to the last digit. Without the `.json`, the
columns of what was sent show "-".

How to read it:

- **Step 1's code phases are those of its 100 ms.** Step 3's are those of the 40 ms after the
  last tracked frame, more than a second later. By then each code has moved on.
- **Step 2's tracked Doppler differs from step 1's by up to 125 Hz.** That's the half of a
  250 Hz bin that acquisition can't see, plus the Doppler's own drift.
- **In step 3, a weak satellite's metric may stay low while it's found exactly where it should
  be.** In a sky without noise, the stronger satellites' codes leaking in limit a weak one's
  search. Where it's found is the proof.
- **Step 0's delay is 38.06 samples (9.29 µs) here.** By its own reckoning that's ±0.02. It's
  the board's own transmit and receive pipeline, most of it its filters, and the cable. From run
  to run it moves by a few hundredths more, 37.97 to 38.06 on one day. It also runs about
  0.04 samples longer than step 5's. With TX1 loud and hardly any noise, step 0 gave
  38.012 ± 0.000 and step 5 gave 37.972. The pulses' band, 128 to 384 kHz, likely passes the
  board's filters a little later than the GPS signal.
- **Step 5 is the proof.** Sent that much early, RX2 hears every satellite 0.09 samples (22 ns)
  early, and every satellite and second lies within 0.019 samples of that. Each chunk plays at
  the counter it was sent for. A satellite that differed, or drifted from second to second,
  would show a timing or code rate error. The few hundredths of a sample left over are step 0's
  error and its offset. Step 5 finds the whole delay, 37.97 samples, every time.
- **RX1 − RX2 starts at about 0.** It drifts by up to a third of a sample over the 20 s, because
  the real satellites move on and the synthetic ones keep the Doppler step 2 handed on.
- **RX2/RX1 is how strong RX2 hears each satellite against RX1.** It comes from their prompts'
  signal power over the 20 s. It's within a dB for every satellite, as step 2 hands on each
  one's amplitude from its last 300 ms with the noise taken out. The median says whether
  `TX_SCALE` fits the bench.
- **RX2's noise is about 14 dB lower than RX1's.** RX2 has no antenna amplifier in front of it.
  Before the first chunk its level is 0.25 % rms, against RX1's 1.2 %. So with each satellite
  as strong as on RX1, the copy on RX2 is the clearer one.
- **RX2's prompt turns over at every bit edge.** That's every 20 ms, at the chunks' starts, 999
  of them in 20 s, and nowhere else.
- **A satellite may be missing from RX1 or RX2 in step 5.** Here G20 and G25 are missing on
  RX1, shown as "-". A weak one near the threshold may not cross it in the 100 ms step 5
  searches.

## Good to know

- **The Doppler includes the board's oscillator.** An error of 1 ppm moves every satellite by
  1.6 kHz. Tracking follows it like any Doppler, and the code loop takes it into account,
  because the code and the carrier come from the same clock.
- **Weak satellites near the threshold come and go.** They differ from one run to the next, and
  between a run and its replay. Frames pass while a step gets ready, so a replay's search may
  start a few frames earlier or later. More gain (`GAIN` in config.py), a better view of the sky
  or a longer search help.
- **`TX_SCALE` holds for `GAIN` and `GAIN_RX2` at 40 dB, with `TX_GAIN` set for the bench's
  attenuator.** RX1's amplitudes grow with `GAIN`, and RX2 hears TX1 through `GAIN_RX2`. Either
  one x dB higher wants `TX_SCALE` x dB lower. A chunk that would clip stops the run.
- **TX1 can be heard on RX1.** At 0 dB (`--force`) and through 33 dB, TX1 leaked into RX1 above
  RX1's own noise, far above the real sky. RX1 then tracked the sent satellites instead, and
  step 5 showed them all at one level and with no drift. If that path is the air to the
  antenna, the signal is out in the room too. At −86.75 dB through 13 dB no leak shows. RX1
  correlated with what was sent over the 20 s stays below −50 dB against RX2, the real sky's own
  share. Keep TX1 low.
- **The slowest frame's hooks may take more than a millisecond now and then.** The socket's
  buffer holds the packets meanwhile, and none is lost as long as the hooks keep up on average.
