# Low-Latency Edge Graph Compression for Sensor Streams (Synthetic)

## 1. Introduction & Motivation
Wearable sensor networks transmit high-frequency time-series graphs over constrained Bluetooth links, causing 38 % battery overhead.

## 2. Proposed Method
We design DeltaSketch, a two-stage quantized delta encoder paired with adaptive window pruning.
As illustrated in Fig. 1, DeltaSketch updates only delta-exceeding edges on device.

## 3. Experimental Results
Evaluated on three wearable datasets (n = 12 subjects), DeltaSketch reduces transmission energy by 44.2 % while retaining 97.6 % F1 accuracy (Table 1).

## 4. Limitations & Conclusion
DeltaSketch assumes stationary sampling intervals and degrades under burst packet loss exceeding 15 %.

Table 1. Synthetic reported outcomes

| Metric | Reported value |
| --- | --- |
| Energy reduction | 44.2 % |
| F1 | 97.6 % |
