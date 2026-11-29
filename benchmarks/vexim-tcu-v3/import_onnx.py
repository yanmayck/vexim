"""Import the signed INT8, power-of-two-scale ONNX Q/DQ linear subset."""
import argparse
from dataclasses import dataclass, replace
import math
from pathlib import Path
import re

import numpy as np
import onnx
from onnx import TensorProto, numpy_helper


@dataclass(frozen=True)
class Linear:
    source: str
    weights: np.ndarray
    scale: float
    bias: np.ndarray
    activation: str = "identity"
    biased: bool = False


def scalar_scale(value):
    if value.dtype != np.float32 or value.size != 1:
        raise ValueError("each scale must be a scalar float32")
    scale = float(value.item())
    mantissa, exponent = math.frexp(scale)
    if mantissa != 0.5 or not -30 <= exponent - 1 <= 30:
        raise ValueError("only positive, power-of-two scales from 2^-30 to 2^30 are supported")
    return scale


def import_graph(model, image, out):
    onnx.checker.check_model(model)
    graph = model.graph
    if any(init.data_location == TensorProto.EXTERNAL for init in graph.initializer):
        raise ValueError("weights must be embedded in the ONNX file")
    constants = {init.name: numpy_helper.to_array(init) for init in graph.initializer}
    inputs = [source for source in graph.input if source.name not in constants]
    if len(inputs) != 1:
        raise ValueError("the importer takes one graph input")
    source = inputs[0]
    tensor = source.type.tensor_type
    dims = [dim.dim_value for dim in tensor.shape.dim]
    if tensor.elem_type != TensorProto.INT8 or len(dims) != 2 or not all(1 <= dim <= 4096 for dim in dims):
        raise ValueError("the input must be INT8 with a fixed [M,K] shape")
    if image.stat().st_size != math.prod(dims):
        raise ValueError("input length disagrees with the ONNX shape")
    out.mkdir(parents=True, exist_ok=True)
    (out / "input.int8").write_bytes(image.read_bytes())
    names = {}
    used = set()

    def alias(name):
        if name not in names:
            safe = name if re.fullmatch(r"[\w.\-]{1,128}", name, flags=re.ASCII) else f"t{len(names)}"
            while safe in used:
                safe += "_"
            names[name] = safe
            used.add(safe)
        return names[name]

    def qparams(scale_name, zero_name):
        zero = constants[zero_name]
        if zero.dtype != np.int8 or zero.size != 1 or zero.item() != 0:
            raise ValueError("only a scalar signed INT8 zero point of 0 is supported")
        return scalar_scale(constants[scale_name])

    lines = [f"input {alias(source.name)} {dims[0]} {dims[1]} input.int8"]
    widths = {source.name: dims[1]}
    dequantized = {}
    linear = {}
    sequence = 0
    for node in graph.node:
        if node.domain not in ("", "ai.onnx") or len(node.output) != 1:
            raise ValueError("expected a single-output standard ONNX operator")
        op, args, destination = node.op_type, list(node.input), node.output[0]
        if op in ("DequantizeLinear", "QuantizeLinear"):
            if len(args) != 3 or any(attr.name != "axis" for attr in node.attribute):
                raise ValueError(f"unsupported {op} encoding")
            data, scale_name, zero_name = args
            scale = qparams(scale_name, zero_name)
            if op == "DequantizeLinear":
                if data not in widths and (data not in constants or constants[data].dtype != np.int8):
                    raise ValueError("DequantizeLinear needs an INT8 input, output or weight initializer")
                dequantized[destination] = data, scale
                continue

            layer = linear[data]
            shift = math.log2(scale / layer.scale)
            if not shift.is_integer() or not 0 <= shift <= 31:
                raise ValueError("output requantization must be a right shift in 0..31")
            bias = layer.bias.astype(np.float64) / layer.scale
            if np.any(~np.isfinite(bias)) or np.any(bias != np.rint(bias)):
                raise ValueError("bias must map exactly to the accumulator scale")
            # Bounded sums preserve exact integer arithmetic in ONNX float32 MatMul.
            worst = 128 * np.abs(layer.weights.astype(np.int32)).sum(axis=0) + np.abs(bias)
            if np.any(worst > 1 << 24):
                raise ValueError("float32 could round the accumulator before requantization")
            width = layer.weights.shape[1]
            weight_file = f"layer{sequence}.weights"
            bias_file = f"layer{sequence}.bias"
            (out / weight_file).write_bytes(layer.weights.tobytes())
            (out / bias_file).write_bytes(bias.astype("<i4").tobytes())
            lines.append(f"linear {alias(layer.source)} {alias(destination)} {width} dense "
                         f"{layer.activation} {int(shift)} {weight_file} {bias_file}")
            widths[destination] = width
            sequence += 1
        elif op == "MatMul" and len(args) == 2 and not node.attribute:
            src, input_scale = dequantized[args[0]]
            weights_name, weight_scale = dequantized[args[1]]
            weight = constants[weights_name]
            if weight.ndim != 2 or weight.shape[0] != widths[src] or not 1 <= weight.shape[1] <= 4096:
                raise ValueError("MatMul requires a constant INT8 weight matrix with compatible K")
            linear[destination] = Linear(src, weight, input_scale * weight_scale,
                                         np.zeros(weight.shape[1], dtype=np.float32))
        elif op == "Add" and len(args) == 2 and not node.attribute:
            layer, bias = linear[args[0]], constants[args[1]]
            if layer.biased or layer.activation != "identity" or bias.dtype != np.float32 or bias.shape != layer.bias.shape:
                raise ValueError("expected one constant float32 bias vector before the activation")
            linear[destination] = replace(layer, bias=bias, biased=True)
        elif op == "Relu" and len(args) == 1 and not node.attribute:
            layer = linear[args[0]]
            if layer.activation != "identity":
                raise ValueError("a linear layer supports one ReLU")
            linear[destination] = replace(layer, activation="relu")
        else:
            raise ValueError(f"unsupported operator or signature {op}")
    for returned in graph.output:
        if returned.name not in widths:
            raise ValueError("graph outputs must be signed INT8 linear results")
        lines.append(f"output {alias(returned.name)}")
    path = out / "model.graph"
    path.write_text("\n".join(lines) + "\n")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        print(import_graph(onnx.load(args.model, load_external_data=False), args.input, args.output))
    except (KeyError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
