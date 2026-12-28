"""Convert Human's Oarriaga TFJS emotion graph to ONNX (offline build tool).
Usage: python convert_human_emotion.py emotion.json emotion.bin output.onnx
Requires numpy and onnx. Runtime inference only needs OpenCV.
"""
import json
import sys
import base64
import numpy as np
import onnx
from onnx import helper as h, numpy_helper as nh, TensorProto

def convert(graph_path, weights_path, output):
    graph = json.load(open(graph_path, encoding="utf8"))
    raw = open(weights_path, "rb").read()
    weights = {}
    offset = 0
    for group in graph["weightsManifest"]:
        for entry in group["weights"]:
            dtype = {"float32": "<f4", "int32": "<i4"}[entry["dtype"]]
            count = int(np.prod(entry["shape"]))
            value = np.frombuffer(raw, dtype=dtype, count=count, offset=offset).reshape(entry["shape"])
            offset += value.nbytes
            weights[entry["name"]] = value
    assert offset == len(raw)
    nodes, initializers, values = [], [], {"input_1": "input"}
    counter = 0
    def name():
        nonlocal counter
        counter += 1
        return f"v{counter}"
    def const(array):
        n = name()
        initializers.append(nh.from_array(np.asarray(array), n))
        return n
    def op(kind, inputs, **attrs):
        n = name()
        nodes.append(h.make_node(kind, inputs, [n], **attrs))
        return n
    def conv(inp, kernel, bias=None, stride=1, padding="VALID", depthwise=False):
        if depthwise:
            kh, kw, channels, multiplier = kernel.shape
            kernel = kernel.transpose(2, 3, 0, 1).reshape(channels * multiplier, 1, kh, kw)
            group = channels
        else:
            kernel = kernel.transpose(3, 2, 0, 1)
            group = 1
        inputs = [inp, const(kernel.copy())]
        if bias is not None:
            inputs.append(const(bias))
        attrs = dict(strides=[stride, stride], group=group, kernel_shape=list(kernel.shape[2:]))
        if padding == "SAME":
            attrs["auto_pad"] = "SAME_UPPER"
        return op("Conv", inputs, **attrs)
    decode = lambda s: base64.b64decode(s).decode()
    for node in graph["modelTopology"]["node"]:
        key, kind = node["name"], node["op"]
        if kind in ("Const", "Placeholder"):
            continue
        ins = node.get("input", [])
        attrs = node.get("attr", {})
        if kind == "_FusedConv2D":
            stride = int(attrs["strides"]["list"]["i"][1])
            padding = decode(attrs["padding"]["s"])
            value = conv(values[ins[0]], weights[ins[1]], weights[ins[2]], stride, padding)
            fused = [decode(s) for s in attrs["fused_ops"]["list"]["s"]]
            if "Relu" in fused:
                value = op("Relu", [value])
        elif kind == "DepthwiseConv2dNative":
            value = conv(values[ins[0]], weights[ins[1]], padding=decode(attrs["padding"]["s"]), depthwise=True)
        elif kind == "MaxPool":
            value = op("MaxPool", [values[ins[0]]], kernel_shape=[3, 3], strides=[2, 2], auto_pad="SAME_UPPER")
        elif kind == "AddV2":
            value = op("Add", [values[i] for i in ins])
        elif kind == "Relu":
            value = op("Relu", [values[ins[0]]])
        elif kind == "Mean":
            value = op("GlobalAveragePool", [values[ins[0]]])
            value = op("Flatten", [value], axis=1)
        elif kind == "Softmax":
            value = op("Softmax", [values[ins[0]]], axis=1)
        elif kind == "Identity":
            value = op("Identity", [values[ins[0]]])
        else:
            raise ValueError(kind)
        values[key] = value
    model = h.make_model(h.make_graph(nodes, "human-oarriaga-emotion",
        [h.make_tensor_value_info("input", TensorProto.FLOAT, [1, 1, 64, 64])],
        [h.make_tensor_value_info(value, TensorProto.FLOAT, [1, 7])], initializers),
        opset_imports=[h.make_opsetid("", 13)], producer_name="ScreenFilter")
    model.ir_version = 8
    onnx.checker.check_model(model)
    onnx.save(model, output)

if __name__ == "__main__":
    convert(*sys.argv[1:])
