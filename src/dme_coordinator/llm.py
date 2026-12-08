"""Thin Claude wrapper: two calls (chat, parse) plus a record/replay cache.

Every request is keyed by a hash of its full contents and saved to `cache_dir`.
  record (default)  use the cache if present, otherwise call Claude and save
  replay            cache only; never calls the API (reviewers can run with no key)
  live              always call Claude, overwrite the cache
Sampling parameters are not accepted by these models, so repeat runs differ; the
cache is what makes a demo or an eval run reproducible. A `salt` (part of the cache key,
never sent to the API) gives an independent sample of the same request: eval repeat runs.
"""

import hashlib
import threading
import json
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

SONNET = "claude-sonnet-5-5"  # caller agent, extraction
HAIKU = "claude-haiku-5-5"  # simulated counterparts
OPUS = "claude-opus-5-5"  # judges: a different, stronger model than the one being graded
PRICE_PER_MTOK = {SONNET: (2.00, 10.00), HAIKU: (0.10, 0.50), OPUS: (4.00, 20.00)}  # (input, output) USD
FALLBACK_BETA = "server-side-fallback-2026-07-01"

T = TypeVar("T", bound=BaseModel)


class CacheMiss(Exception):
    pass


class LLMRefused(Exception):
    pass


class LLM:
    def __init__(self, cache_dir: Path = Path(__file__).resolve().parents[2] / "cache" / "llm",
                 mode: str = "record", client=None, salt: str = ""):
        self.cache_dir, self.mode, self.salt = Path(cache_dir), mode, salt
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._client = client
        self.usage: dict[str, dict[str, int]] = {}
        self._lock = threading.Lock()  # the eval runs calls in parallel threads
        self._key_locks: dict[str, threading.Lock] = {}  # one in-flight API call per distinct request
        self._fresh: set[str] = set()  # keys fetched by this process (so live mode fetches each once)

    @property
    def client(self):
        if self._client is None:
            import anthropic
            from dotenv import load_dotenv

            load_dotenv()
            self._client = anthropic.Anthropic()
        return self._client

    def chat(self, model: str, system: str, messages: list[dict], max_tokens: int = 2000,
             effort: str = "low") -> str:
        req = dict(model=model, system=system, messages=messages, max_tokens=max_tokens,
                   output_config={"effort": effort})
        return self._cached("chat", req, None)["text"]

    def parse(self, model: str, system: str, messages: list[dict], schema: type[T], max_tokens: int = 8000,
              effort: str = "medium") -> T:
        req = dict(model=model, system=system, messages=messages, max_tokens=max_tokens,
                   output_config={"effort": effort})
        return schema.model_validate(self._cached("parse", req, schema)["parsed"])

    def cost(self) -> float:
        return sum(u["in"] / 1e6 * PRICE_PER_MTOK[m][0] + u["out"] / 1e6 * PRICE_PER_MTOK[m][1]
                   for m, u in self.usage.items() if m in PRICE_PER_MTOK)

    # --- internals ---------------------------------------------------------------

    def _cached(self, kind: str, req: dict, schema: type[BaseModel] | None) -> dict:
        key_src = {"kind": kind, **req, "schema": schema.model_json_schema() if schema else None}
        if self.salt:  # empty salt keeps the original keys, so the committed cache stays valid
            key_src["salt"] = self.salt
        key = hashlib.sha256(json.dumps(key_src, sort_keys=True, default=str).encode()).hexdigest()[:20]
        path = self.cache_dir / f"{key}.json"
        with self._lock:
            u = self.usage.setdefault(req["model"], {"calls": 0, "cached": 0, "in": 0, "out": 0})
            key_lock = self._key_locks.setdefault(key, threading.Lock())
        with key_lock:  # a second identical request waits for the first, then reads its answer
            if path.exists() and (self.mode != "live" or key in self._fresh):
                with self._lock:
                    u["cached"] += 1
                return json.loads(path.read_text())
            if self.mode == "replay":
                raise CacheMiss(f"no cached response for this {kind} request ({key}); run without --replay")
            record = self._call(kind, req, schema)
            path.write_text(json.dumps({"request": key_src, **record}, indent=2, default=str))
            with self._lock:
                self._fresh.add(key)
                u["calls"] += 1
                u["in"] += record["usage"]["in"]
                u["out"] += record["usage"]["out"]
        return record

    def _call(self, kind: str, req: dict, schema: type[BaseModel] | None) -> dict:
        # Sonnet 5.5 gets server-side refusal fallbacks; Haiku 5.5 has none (we raise instead).
        if req["model"] == SONNET:
            api = self.client.beta.messages
            extra = dict(betas=[FALLBACK_BETA], fallbacks="default")
        else:
            api = self.client.messages
            extra = {}
        if kind == "parse":
            resp = api.parse(**req, **extra, output_format=schema)
        else:
            resp = api.create(**req, **extra)
        if resp.stop_reason == "refusal":
            raise LLMRefused(f"{req['model']} declined: {getattr(resp, 'stop_details', None)}")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError(f"{req['model']} hit max_tokens; raise max_tokens")
        text = "".join(b.text for b in resp.content if b.type == "text")
        parsed = resp.parsed_output.model_dump(mode="json") if kind == "parse" else None
        return {"text": text, "parsed": parsed, "model": resp.model,
                "usage": {"in": resp.usage.input_tokens, "out": resp.usage.output_tokens}}
