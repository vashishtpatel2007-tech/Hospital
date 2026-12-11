"""Serve one AutoScientist checkpoint on the Mac's loopback interface."""

import argparse
from threading import Lock

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .classifier import INSTRUCTIONS


class Utterance(BaseModel):
    text: str = Field(min_length=1, max_length=640)


def build_app(model_path: str, adapter_path: str) -> FastAPI:
    from mlx_lm import generate, load

    model, tokenizer = load(model_path, adapter_path=adapter_path)
    lock = Lock()

    def classify(text: str) -> str:
        messages = [
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": f"Caller: {text}"},
        ]
        tokens = tokenizer.apply_chat_template(messages, tokenize=True, add_generation_prompt=True, enable_thinking=False)
        label = generate(model, tokenizer, prompt=tokens, max_tokens=12).strip()
        return label if label in {"NONE", "URGENT", "EMERGENCY"} else ""

    classify("I need an appointment.")  # Complete warm-up before accepting calls.
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/health")
    def health():
        return {"ready": True}

    @app.post("/classify")
    def request_label(body: Utterance):
        if not lock.acquire(blocking=False):
            raise HTTPException(503, "Classifier is busy")
        try:
            return {"label": classify(body.text)}
        finally:
            lock.release()

    return app


def main():
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--adapter", required=True)
    parser.add_argument("--port", type=int, default=8185)
    args = parser.parse_args()
    uvicorn.run(build_app(args.model, args.adapter), host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
