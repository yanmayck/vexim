# AMD EPYC VNNI reference

This benchmark takes the raw fixtures from the FPGA runner. A fixture contains
64 signed INT8 activations followed by 64 rows of eight signed INT8 weights.
Each row corresponds to one activation and is ordered by output channel.

The runner measures prepacked dense and compact layouts. The compact layout
omits a row when all eight weights are zero. VNNI evaluates four unsigned
activations times four signed weights in each of eight output lanes, with
a correction for shifting the signed activations by 128. An independent
scalar loop verifies all eight INT32 outputs in both modes.

Run on a machine with AVX-512 VNNI and VL, GCC and Python 3 from the repo root:

```sh
cpu=$(python3 -c 'import os; print(min(os.sched_getaffinity(0)))')
taskset -c "$cpu" python3 benchmarks/processor-ai/native/run.py \
  --output build/processor-ai-native path/to/fixtures/*.bin
```

Each of seven samples contains 200,000 operations on warm prepacked inputs.
The wall-clock samples include function and loop overhead. Input packing,
file reads, and correctness validation occur outside the timed loop. The
median measures throughput per call in this repeated, single-threaded test.
Novel vectors, preparation costs, and host/device transfers can change
end-to-end latency.
