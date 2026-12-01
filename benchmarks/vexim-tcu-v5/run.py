"""Run the Verilator benchmark suite on a single 32×32 tile."""
import importlib.util
from pathlib import Path

from fused_ffn import benchmark

spec = importlib.util.spec_from_file_location(
    "vexim_tcu_reference", Path(__file__).resolve().parents[1] / "vexim-tcu-v4/run.py")
v4 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v4)

if __name__ == "__main__":
    v4.main(v5=True, fused_benchmark=benchmark)
