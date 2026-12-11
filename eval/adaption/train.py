"""Prepare a synthetic routing dataset for the first AutoScientist experiment."""

import argparse
import csv
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep

import yaml
from dotenv import load_dotenv

from safety.classifier import INSTRUCTIONS


BASE_MODEL = "Qwen/Qwen3.5-4B"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", help="Reuse an existing uploaded dataset")
    parser.add_argument("--launch", action="store_true", help="Start one training iteration using sponsor credits")
    args = parser.parse_args()

    from adaption import Adaption

    load_dotenv()
    client = Adaption(default_headers={"X-Organization-Id": os.environ["ADAPTION_ORGANIZATION_ID"]}
                      if os.getenv("ADAPTION_ORGANIZATION_ID") else {}, max_retries=0)
    dataset_id = args.dataset
    if not dataset_id:
        seed = yaml.safe_load(Path(__file__).with_name("seed.yaml").read_text())
        with TemporaryDirectory() as temporary:
            source = Path(temporary) / "sahay-routing.csv"
            with source.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(("prompt", "completion"))
                for language in seed.values():
                    for label, examples in language.items():
                        writer.writerows((f"{INSTRUCTIONS}\nCaller: {text}", label) for text in examples)
            dataset_id = client.datasets.upload_file(
                source, name="Sahay L2 synthetic routing seed", processing_mode="raw",
                column_mapping={"prompt": "prompt", "completion": "completion"},
            ).dataset_id
    print("Dataset", dataset_id, flush=True)
    for _ in range(18):
        status = client.datasets.get_status(dataset_id)
        if status.status == "failed":
            raise SystemExit("Dataset ingestion failed")
        if status.row_count:
            print("Rows", status.row_count, flush=True)
            break
        sleep(3)
    else:
        raise SystemExit("Dataset is still processing. Reuse the ID with --dataset.")

    recommended = client.autoscientist.recommend_hyperparams(dataset_id=dataset_id, model=BASE_MODEL)
    print("Recommendation", recommended.model_dump(exclude_none=True), flush=True)
    if args.launch:
        run = client.autoscientist.create(
            dataset_id=dataset_id, model=BASE_MODEL, training_method="instruction", data_format="instruction",
            augmentation_domain_rows=1012, max_iterations=1, idempotency_key="sahay-l2-seed-v1",
        )
        print("Training run", run.id, run.status, flush=True)


if __name__ == "__main__":
    main()
