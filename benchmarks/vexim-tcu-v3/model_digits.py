"""Train an MLP on scikit-learn digits and export a symmetric INT8 ONNX model."""
import argparse
from pathlib import Path

import numpy as np
from onnx import TensorProto, helper, numpy_helper, save
from onnx.reference import ReferenceEvaluator
from sklearn.datasets import load_digits
from sklearn.model_selection import train_test_split
from sklearn.neural_network import MLPClassifier


def scale_for(values, max_code=120):
    magnitude = max(float(np.max(np.abs(values))), 2.0 ** -24)
    return float(2.0 ** np.ceil(np.log2(magnitude / max_code)))


def model(output):
    digits, labels = load_digits(return_X_y=True)
    train, test, ytrain, ytest = train_test_split(digits / 16, labels, test_size=0.2,
                                                  random_state=2026, stratify=labels)
    network = MLPClassifier((64,), random_state=2026, solver="lbfgs", max_iter=500)
    network.fit(train, ytrain)

    nodes, initializers = [], []
    def constant(name, value, dtype):
        initializers.append(numpy_helper.from_array(np.asarray(value, dtype=dtype), name))
        return name

    zero = constant("zero", 0, np.int8)
    source = "pixels"
    scale = 1 / 64
    current = np.rint(train / scale).astype(np.int8)
    for i, (weight, offset) in enumerate(zip(network.coefs_, network.intercepts_)):
        relu = i == 0
        src = f"x{i}"
        ws = scale_for(weight)
        packed = np.rint(weight / ws).clip(-128, 127).astype(np.int8)
        acc_scale = scale * ws
        bias = np.rint(offset / acc_scale).astype(np.int32)
        acc = current.astype(np.int32) @ packed.astype(np.int32) + bias
        value = acc * acc_scale
        if relu:
            value = np.maximum(value, 0)
        yscale = max(acc_scale, scale_for(value))
        dest = "hidden" if relu else "logits"
        nodes.extend([
            helper.make_node("DequantizeLinear", [source, constant(f"xs{i}", scale, np.float32), zero], [src]),
            helper.make_node("DequantizeLinear", [constant(f"wq{i}", packed, np.int8),
                                                constant(f"ws{i}", ws, np.float32), zero], [f"w{i}"]),
            helper.make_node("MatMul", [src, f"w{i}"], [f"dot{i}"]),
            helper.make_node("Add", [f"dot{i}", constant(f"bias{i}", bias * acc_scale, np.float32)], [f"biased{i}"]),
        ])
        quantize = f"biased{i}"
        if relu:
            quantize = "relu"
            nodes.append(helper.make_node("Relu", [f"biased{i}"], [quantize]))
        nodes.append(helper.make_node("QuantizeLinear",
                                     [quantize, constant(f"ys{i}", yscale, np.float32), zero], [dest]))
        source, scale = dest, yscale
        current = np.rint(value / scale).clip(-128, 127).astype(np.int8)

    image = np.rint(test * 64).astype(np.int8)
    graph = helper.make_graph(nodes, "DigitsMLP",
                             [helper.make_tensor_value_info("pixels", TensorProto.INT8, list(image.shape))],
                             [helper.make_tensor_value_info("logits", TensorProto.INT8, [len(test), 10])],
                             initializers)
    network_onnx = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 19)])
    output.mkdir(parents=True, exist_ok=True)
    save(network_onnx, output / "digits.onnx")
    (output / "pixels.int8").write_bytes(image.tobytes())
    expected = ReferenceEvaluator(network_onnx).run(None, {"pixels": image})[0]
    (output / "onnx-logits.int8").write_bytes(expected.tobytes())
    np.savetxt(output / "labels.txt", ytest, fmt="%d")
    print(f"float_accuracy={network.score(test, ytest):.6f}")
    print(f"onnx_int8_accuracy={np.mean(expected.argmax(axis=1) == ytest):.6f} samples={len(ytest)}")


def verify(output, csv):
    labels = np.loadtxt(output / "labels.txt", dtype=np.int32)
    shape = (labels.size, 10)
    expected = np.fromfile(output / "onnx-logits.int8", dtype=np.int8).reshape(shape)
    actual = np.loadtxt(csv, delimiter=",", skiprows=1, usecols=(1, 2, 3), dtype=np.int32)
    coordinates = np.indices(shape).reshape(2, -1).T
    if not np.array_equal(actual[:, :2], coordinates) or not np.array_equal(actual[:, 2], expected.ravel()):
        raise ValueError("the RTL logits differ from the independent ONNX reference")
    correct = np.count_nonzero(actual[:, 2].reshape(shape).argmax(axis=1) == labels)
    print(f"matched_logits={expected.size} correct={correct} images={labels.size} accuracy={correct/labels.size:.6f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--verify", type=Path, help="compare a Verilator CSV with the saved ONNX reference")
    args = parser.parse_args()
    if args.verify:
        verify(args.output, args.verify)
    else:
        model(args.output)
