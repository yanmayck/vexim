"""Map the v5.1 Verilator gate pulse counts to the corresponding ASAP7 ICG outputs."""

import argparse
import json
from pathlib import Path


def annotations(sample):
    cycles = sample["cycles"]
    if cycles <= 0:
        raise ValueError("activity requires a positive cycle count")
    gates = {}

    def gate(instance, pulses):
        if not 0 <= pulses <= cycles:
            raise ValueError(f"invalid pulse count for {instance}")
        gates[f"{instance}.icg/GCLK"] = pulses / cycles

    for strip in range(2):
        for parity in range(2):
            for slot in range(2):
                port = f"stripes[{parity}].slots[{slot}].ram.bank_gate.gate"
                index = 2 * parity + slot
                path = f"engine.operand_strips[{strip}]"
                for bank in range(4):
                    gate(f"{path}.banks[{bank}].{port}", sample["sram"][16 * strip + 4 * bank + index])
                for side in range(2):
                    gate(f"{path}.scales[{side}].separate_port.{port}",
                         sample["sram"][32 + 8 * strip + 4 * side + index])
        gate(f"engine.result_stripes[{strip}].gated_result.gate", sample["fold"][5 + strip])
    for row in range(32):
        gate(f"engine.rows[{row}].gate", sample["rows"][row])
        for group in range(4):
            path = f"engine.epilogue_rows[{row}].gated_epilogue.groups[{group}]"
            gate(f"{path}.fold_gate", sample["fold"][group])
            gate(f"{path}.sum_gate", sample["accumulation"][group])
    for lane in range(8):
        gate(f"engine.ingress[{lane}].gated_ingress.gate", sample["ingress"][lane])
    gate("output_gate.gate", sample["output"])
    return gates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("simulation", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    workload = json.loads(args.simulation.read_text())["fused_ffn"]["workloads"]["mx4-2:4"]["resident"]
    sample = workload["switching_activity"]
    gates = annotations(sample)
    payload_activity = sample["input_payload_transitions"] / (sample["cycles"] * 1024)
    if not 0 <= payload_activity <= 1:
        raise ValueError("invalid per-bit payload transition rate")
    lines = [f"set tcu51_workload_tokens {int(workload['shape'][0])}",
             f"set tcu51_payload_activity {payload_activity:.12g}", "set tcu51_icg_activity {"]
    lines.extend(f"    {{{pin}}} {duty:.12g}" for pin, duty in gates.items())
    args.output.write_text("\n".join(lines + ["}", ""]))


if __name__ == "__main__":
    main()
