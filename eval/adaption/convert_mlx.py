"""Convert the AutoScientist Qwen3.5 PEFT adapter to MLX weights."""

import argparse
import json
from pathlib import Path
import re


_PEFT_KEY = re.compile(r"base_model\.model\.model\.language_model\.(layers\.\d+\..+)\.lora_([AB])\.weight")


def convert(source: Path, destination: Path):
    import mlx.core as mx

    config = json.loads((source / "adapter_config.json").read_text())
    if (config["peft_type"] != "LORA" or config.get("use_dora") or config.get("use_rslora")
            or config.get("rank_pattern") or config.get("alpha_pattern")):
        raise ValueError("This converter expects the run's fixed-rank Qwen3.5 LoRA export")
    destination.mkdir(parents=True, exist_ok=True)
    weights = mx.load(str(source / "adapter_model.safetensors"))
    converted = {}
    keys = set()
    layers = set()
    for name, tensor in weights.items():
        if not (match := _PEFT_KEY.fullmatch(name)):
            raise ValueError(f"Unexpected adapter weight: {name}")
        target, leaf = match.groups()
        converted[f"language_model.model.{target}.lora_{leaf.lower()}"] = tensor.T
        _, layer, linear = target.split(".", 2)
        layers.add(int(layer))
        keys.add(linear)
    # Each targeted layer has two matrices. Reject an incomplete export before it can serve.
    if any(name[:-1] + ("b" if name.endswith("a") else "a") not in converted for name in converted):
        raise ValueError("The adapter is missing a matrix")
    options = {
        "fine_tune_type": "lora",
        "num_layers": max(layers) + 1,
        "lora_parameters": {"rank": config["r"], "scale": config["lora_alpha"] / config["r"],
                            "dropout": 0.0, "keys": sorted(keys)},
    }
    mx.save_safetensors(str(destination / "adapters.safetensors"), converted)
    (destination / "adapter_config.json").write_text(json.dumps(options, indent=2) + "\n")
    return len(converted)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    print(f"Converted {convert(args.source, args.destination)} tensors")


if __name__ == "__main__":
    main()
