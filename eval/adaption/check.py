"""Check exact routing labels, abstentions and latency on synthetic held-out utterances."""

from collections import Counter
import argparse
import os
from pathlib import Path
from time import perf_counter

from dotenv import load_dotenv
import httpx
import yaml

from safety.classifier import LABELS, adaption_label, local_label


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    endpoint = parser.add_mutually_exclusive_group(required=True)
    endpoint.add_argument("--local-url", help="Loopback URL serving an exported checkpoint")
    endpoint.add_argument("--model", help="Adaption Responses API model or stack identifier")
    args = parser.parse_args()
    load_dotenv()
    key = os.environ["ADAPTION_API_KEY"] if args.model else ""
    organization = os.getenv("ADAPTION_ORGANIZATION_ID", "")
    results = Counter()
    times = []
    for case in yaml.safe_load(Path(__file__).with_name("holdout.yaml").read_text()):
        start = perf_counter()
        try:
            label = (local_label(case["text"], args.local_url) if args.local_url else
                     adaption_label(case["text"], args.model, key, organization))
        except (httpx.HTTPError, ValueError, KeyError):
            label = ""
        times.append(perf_counter() - start)
        result = label if label in {"NONE", "URGENT", "EMERGENCY"} else "ABSTAIN"
        results[case["language"], case["label"], result] += 1

    for (language, expected, actual), count in sorted(results.items()):
        print(f"{language} {expected} → {actual}: {count}")
    print("Exact matches:", sum(count for (_, expected, actual), count in results.items() if expected == actual),
          "/", len(times))
    routes = sum(count for (_, expected, actual), count in results.items()
                 if actual != "ABSTAIN" and (expected in LABELS) == (actual in LABELS))
    print("Correct nurse-review decisions:", routes, "/", len(times))
    print(f"Slowest request: {max(times):.3f} s")


if __name__ == "__main__":
    main()
