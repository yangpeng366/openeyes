# What a cheaper OCR image costs in recognition

*Measured on this machine on 2026-12-21 in `D:\gitAll\openeyes`, with the
default engine (RapidOCR via `rapidocr_onnxruntime`) on real window
captures. These are local measurements on two images, not an end-to-end
scene-reading score: the scene pipeline also spends time on the
accessibility tree and on the contours. The command is in
[Reproduce](#6-reproduce).*

## 1. The question

The scene pipeline reads a window capture with OCR. The plan behind this
measurement was that a cheaper image gets the read under three seconds:
crop to the region of interest, downsample, or split the image into
tiles that can be read in parallel. Each of those trades recognition for
speed, so a speed number without the recognition number is not a result.

The harness therefore reports both, for every variant: the latency
(p50/p95 over nine runs), the CPU time, the peak resident memory, the
size of the text produced, and - against the full read of the same image
- the line-level precision, recall and F1 and a character error rate.

## 2. What was read

Two real captures, taken with OpenEyes itself (`eyes capture`):

| Image | Window | Size |
| --- | --- | --- |
| `edge.png` | Edge, 3 tabs | 2258 x 1357 |
| `chatgpt.png` | ChatGPT | 2240 x 1339 |

The comparison is line-level: a line of a variant counts as found when
its normalised text (lower case, punctuation and spaces removed) appears
in the full reading. The CER is an edit distance over the concatenated
normalised texts.

## 3. The numbers

`python examples/bench_ocr_roi.py --image edge.png --image chatgpt.png --runs 9`

**edge.png, 2258 x 1357**

| Variant | p50 ms | p95 ms | CPU p50 ms | peak RSS MiB | precision | recall | F1 | CER | lines |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| full (reference) | 6433 | 7127 | 47031 | 569 | - | - | - | - | 126 |
| scale75 | 6643 | 8541 | 47500 | 440 | 0.781 | 0.794 | 0.787 | 0.248 | 128 |
| scale50 | 5041 | 6500 | 36406 | 280 | 0.630 | 0.540 | 0.581 | 0.338 | 108 |
| gray | 7583 | 9862 | 52859 | 570 | 0.839 | 0.865 | 0.852 | 0.072 | 130 |
| tiles2 | 9543 | 11647 | 65234 | 447 | 0.844 | 0.818 | 0.831 | 0.145 | 122 |

**chatgpt.png, 2240 x 1339**

| Variant | p50 ms | p95 ms | CPU p50 ms | peak RSS MiB | precision | recall | F1 | CER | lines |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| full (reference) | 10173 | 12772 | 69000 | 558 | - | - | - | - | 132 |
| scale75 | 12339 | 15253 | 69031 | 425 | 0.839 | 0.788 | 0.812 | 0.215 | 124 |
| scale50 | 7088 | 9160 | 46734 | 282 | 0.611 | 0.500 | 0.550 | 0.360 | 108 |
| gray | 10347 | 13859 | 70594 | 559 | 0.906 | 0.879 | 0.892 | 0.152 | 128 |
| tiles2 | 11857 | 14115 | 76313 | 448 | 0.897 | 0.856 | 0.876 | 0.183 | 126 |

## 4. What the numbers say

**The hypothesis is not supported on this machine.** None of the
image-level variants reaches three seconds, and the one that comes
closest costs the recognition.

* **Downsampling is the only speed-up, and it is not worth it.** Halving
  the image saves 22 % (edge) and 30 % (chatgpt) of the wall time and
  halves the peak memory, but a third of the characters are wrong
  (CER 0.34 and 0.36) and half the lines are lost (recall 0.54 and
  0.50). A quarter-size downsample is not even faster than the full
  read. By the plan's own rule - a speed number without the recognition
  number is not a result - `scale50` is **rejected**.
* **Grayscale keeps the text and costs time.** The recognition is the
  closest to the reference (CER 0.07 on edge), and the read is 18 % and
  2 % slower. **Rejected.**
* **Tiling is slower, not faster.** Two halves cost 48 % and 17 % more
  wall time than one full read: the per-call overhead dominates, and the
  split also loses lines at the seam (F1 0.83 and 0.88). The idea only
  pays if the tiles are read *in parallel*, which this measurement does
  not do. **Rejected as measured, worth one more measurement with real
  parallelism.**
* **The wall time is not the CPU time.** The full read of `edge.png`
  spends 6.4 s of wall time and 47 s of CPU: onnxruntime runs the
  detector and the recogniser over many boxes on many threads. The cost
  is therefore driven by *how many boxes are recognised*, not by the
  pixel count - which is why shrinking the image (fewer, smaller boxes)
  costs accuracy without buying much time.

## 5. What is left to try

The lever that the measurement points at is the engine configuration, not
the image:

1. **How many boxes get recognised.** The detector's input scale and the
   minimum box size decide how many crops the recogniser sees. Dropping
   the boxes that are too small to read would cut the recogniser work
   directly; the cost is measured as "lines lost", so the bars have to
   be reported, not assumed.
2. **Which engine runs.** PaddleOCR is installed on this machine and was
   not compared. That is a different engine, not a different picture, so
   it needs the same treatment before it can be called faster.
3. **Real parallelism for the tiles.** Two tiles read in two processes
   could beat the full read; one tile read after the other does not, as
   measured.

None of these has been measured yet, so none of them is a result.

## 6. Reproduce

```
cd D:\gitAll\openeyes
python -m openeyes.cli.main windows list
python -m openeyes.cli.main capture --window <hwnd> --out %TEMP%\oe-ocr-bench\edge.png
python examples/bench_ocr_roi.py --image %TEMP%\oe-ocr-bench\edge.png --runs 9
```

## 7. One honest note about the earlier number

The baseline this work started from says the OCR read of a 2258 x 1357
page took 3.04 s hot. This measurement puts the same size at 6.4 s
(edge) and 10.2 s (chatgpt), with the default engine, nine runs. The
earlier figure's sample and engine settings were not recorded, so the
two cannot be compared - the earlier number is **存疑** and the numbers
in this document are the ones that can be reproduced.

What this does not change: the relative comparison between the variants,
which is measured on the same images, with the same engine, in the same
run.
