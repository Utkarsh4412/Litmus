"""Free-plan-only Groq transport with a shared rolling quota and durable replies."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import sqlite3
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

from benchmarking.answers import CallFailed, Reply
from benchmarking.journal import fingerprint

FREE_MODELS = {"openai/gpt-oss-120b", "openai/gpt-oss-20b"}
FREE_TOKENS_PER_DAY = 200_000
FREE_REQUESTS_PER_DAY = 1_000
FREE_TOKENS_PER_MINUTE = 8_000
FREE_REQUESTS_PER_MINUTE = 30
WINDOW = 86_400
GEN_COMPLETION = 256
JUDGE_COMPLETION = 192
TOKEN_OVERHEAD = 256
RATE_LIMIT_SOURCE = "https://console.groq.com/docs/rate-limits"


class QuotaPause(RuntimeError):
    """A resumable stop. The current answer must stay unfinished."""


class MinuteWait(RuntimeError):
    def __init__(self, seconds: float):
        self.seconds = seconds


def _limit(name: str, default: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError as error:
        raise ValueError(f"{name} must be an integer at most {maximum}.") from error
    if not 1 <= value <= maximum:
        raise ValueError(f"{name} must be from 1 to {maximum}.")
    return value


@dataclass(frozen=True)
class GroqConfig:
    base_url: str
    generator: str
    judge: str
    daily_tokens: int
    daily_requests: int

    @classmethod
    def from_env(cls) -> GroqConfig:
        url = urlsplit(os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1"))
        if (url.scheme != "https" or url.netloc not in {"api.groq.com", "api.groq.com:443"}
                or url.path.rstrip("/") != "/openai/v1" or url.query or url.fragment):
            raise ValueError("GROQ_BASE_URL must use Groq's official HTTPS API.")
        generator = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
        judge = os.environ.get("GROQ_JUDGE_MODEL", "openai/gpt-oss-20b")
        if {generator, judge} != FREE_MODELS:
            raise ValueError("Select different generator and judge IDs from the documented free Groq pair.")
        return cls(url.geturl().rstrip("/"), generator, judge,
                   _limit("GROQ_DAILY_TOKEN_BUDGET", 180_000, FREE_TOKENS_PER_DAY),
                   _limit("GROQ_DAILY_REQUEST_BUDGET", 900, FREE_REQUESTS_PER_DAY))


def credential(root: Path) -> str:
    secret_file = root / ".env"
    ignored = subprocess.run(["git", "check-ignore", "--quiet", "--", ".env"], cwd=root, check=False)
    if ignored.returncode or not secret_file.is_file() or secret_file.is_symlink():
        raise ValueError("Groq requires an ignored, untracked repository .env file.")
    key = dotenv_values(secret_file, interpolate=False).get("GROQ_API_KEY")
    if not key or not re.fullmatch(r"gsk_[A-Za-z0-9_\-]+", key):
        raise ValueError("Set GROQ_API_KEY in the ignored repository .env file.")
    return key


def require_free_approval(path: Path | None, plan_hash: str) -> None:
    expected = {"approved": True, "groq_free_plan_confirmed": True, "plan_sha256": plan_hash}
    supplied = json.loads(path.read_text(encoding="utf-8-sig")) if path else None
    if (not isinstance(supplied, dict) or supplied.get("approved") is not True
            or supplied.get("groq_free_plan_confirmed") is not True or supplied != expected):
        raise ValueError("Groq execution requires approval matching this dry run and confirming a free-only organization.")


def payload(model: str, prompt: str, schema: dict, *, judge: bool) -> dict:
    return {
        "model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0,
        "reasoning_effort": "low", "include_reasoning": False,
        "max_completion_tokens": JUDGE_COMPLETION if judge else GEN_COMPLETION,
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "judge" if judge else "answer", "strict": True, "schema": schema,
        }},
    }


def token_bounds(request: dict) -> tuple[int, int]:
    prompt = request["messages"][0]["content"]
    schema = request["response_format"]["json_schema"]["schema"]
    return len(prompt.encode()) + len(json.dumps(schema).encode()) + TOKEN_OVERHEAD, request["max_completion_tokens"]


def retry_seconds(header: str | None, now: float, fallback: int) -> float:
    if header is None:
        return fallback
    try:
        delay = float(header)
    except ValueError:
        try:
            delay = parsedate_to_datetime(header).timestamp() - now
        except (TypeError, ValueError, OverflowError):
            return fallback
    return max(float(fallback), delay) if math.isfinite(delay) else fallback


class FreeLedger:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path, timeout=15)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS attempts (
                id INTEGER PRIMARY KEY, run TEXT NOT NULL, label TEXT NOT NULL, model TEXT NOT NULL,
                request TEXT NOT NULL, at REAL NOT NULL, tokens INTEGER NOT NULL, state TEXT NOT NULL,
                reply TEXT, error TEXT
            );
            CREATE INDEX IF NOT EXISTS groq_attempt_time ON attempts(at);
            CREATE INDEX IF NOT EXISTS groq_attempt_reply ON attempts(run, label, request, state);
            CREATE TABLE IF NOT EXISTS cooldown (id INTEGER PRIMARY KEY CHECK(id=1), until REAL NOT NULL);
            INSERT OR IGNORE INTO cooldown VALUES(1, 0);
        """)

    def reserve(self, run: str, label: str, model: str, request: str, tokens: int,
                config: GroqConfig, now: float) -> int | Reply:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            cached = self.db.execute("""
                SELECT reply FROM attempts WHERE run=? AND label=? AND request=? AND state='succeeded'
                ORDER BY id DESC LIMIT 1
            """, (run, label, request)).fetchone()
            if cached:
                return Reply(**json.loads(cached[0]))
            cooldown, = self.db.execute("SELECT until FROM cooldown WHERE id=1").fetchone()
            if now < cooldown:
                raise QuotaPause(f"Groq cooldown has {math.ceil(cooldown-now)} seconds remaining.")
            spent, requests = self.db.execute("""
                SELECT COALESCE(SUM(tokens), 0), COUNT(*) FROM attempts WHERE at>?
            """, (now - WINDOW,)).fetchone()
            if spent + tokens > config.daily_tokens or requests >= config.daily_requests:
                raise QuotaPause("Groq rolling 24-hour budget reached. Resume the same run after quota frees up.")
            minute_tokens, minute_requests, oldest = self.db.execute("""
                SELECT COALESCE(SUM(tokens), 0), COUNT(*), MIN(at) FROM attempts WHERE model=? AND at>?
            """, (model, now - 60)).fetchone()
            if minute_tokens + tokens > FREE_TOKENS_PER_MINUTE or minute_requests >= FREE_REQUESTS_PER_MINUTE:
                if oldest is None:
                    raise QuotaPause("This request exceeds the Groq free per-minute token limit.")
                raise MinuteWait(max(0.05, oldest + 60 - now))
            cursor = self.db.execute("""
                INSERT INTO attempts(run,label,model,request,at,tokens,state)
                VALUES(?,?,?,?,?,?,'reserved')
            """, (run, label, model, request, now, tokens))
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def finish(self, attempt: int, *, reply: Reply | None = None, error: str | None = None,
               cooldown: float = 0) -> None:
        with self.db:
            if reply is None:
                self.db.execute("UPDATE attempts SET state='failed', error=? WHERE id=?", (error, attempt))
            else:
                self.db.execute("""UPDATE attempts SET state='succeeded', tokens=?, reply=? WHERE id=?""",
                                (reply.tokens_in + reply.tokens_out, json.dumps(asdict(reply)), attempt))
            if cooldown:
                self.db.execute("UPDATE cooldown SET until=MAX(until, ?) WHERE id=1", (cooldown,))

    def calls(self, run: str) -> list[dict]:
        result = []
        for id_, label, model, state, tokens, reply, error in self.db.execute("""
            SELECT id,label,model,state,tokens,reply,error FROM attempts WHERE run=? ORDER BY id
        """, (run,)):
            value = json.loads(reply) if reply is not None else {}
            result.append({"id": id_, "label": label, "model": model, "state": state, "error": error,
                           "usage_or_reservation_tokens": tokens, "reserved_or_charged_microusd": 0,
                           "input_tokens": value.get("tokens_in"), "output_tokens": value.get("tokens_out")})
        return result


class GroqModel:
    def __init__(self, config: GroqConfig, ledger: FreeLedger, run: str, client: httpx.AsyncClient,
                 *, check_disk: Callable[[], None]):
        self.config = config
        self.ledger = ledger
        self.run = run
        self.client = client
        self.check_disk = check_disk

    async def acquire(self, label: str, model: str, signature: str, reservation: int) -> int | Reply:
        while True:
            self.check_disk()
            try:
                return self.ledger.reserve(self.run, label, model, signature, reservation, self.config, time.time())
            except MinuteWait as wait:
                await asyncio.sleep(wait.seconds)

    async def call(self, label: str, prompt: str, shape: dict, max_tokens: int, seed: int) -> Reply:
        judge = label.endswith(":judge")
        model = self.config.judge if judge else self.config.generator
        request = payload(model, prompt, shape, judge=judge)
        signature = fingerprint(request)
        reservation = sum(token_bounds(request))
        request_ms = 0.0
        for index in range(3):
            acquired = await self.acquire(label, model, signature, reservation)
            if isinstance(acquired, Reply):
                return acquired
            started = time.perf_counter()
            try:
                response = await self.client.post(self.config.base_url + "/chat/completions", json=request)
            except httpx.TransportError as error:
                request_ms += (time.perf_counter() - started) * 1000
                reason = type(error).__name__
                self.ledger.finish(acquired, error=reason)
            else:
                request_ms += (time.perf_counter() - started) * 1000
                if response.is_success:
                    try:
                        value = response.json()
                        usage = value["usage"]
                        text = value["choices"][0]["message"]["content"]
                        counts = usage["prompt_tokens"], usage["completion_tokens"]
                        if value["model"] != model or not isinstance(text, str) or any(
                            type(n) is not int or n < 0 for n in counts
                        ):
                            raise ValueError("invalid Groq output")
                    except (TypeError, ValueError, KeyError, IndexError):
                        self.ledger.finish(acquired, error="invalid_provider_response")
                        raise CallFailed("invalid_provider_response") from None
                    reply = Reply(text, *counts, 0, request_ms)
                    over = sum(counts) > reservation
                    self.ledger.finish(acquired, reply=reply, cooldown=time.time() + WINDOW if over else 0)
                    if over:
                        raise QuotaPause("Groq reported usage above the reservation. New calls are paused for 24 hours.")
                    return reply
                reason = f"http_{response.status_code}"
                if response.status_code == 429:
                    now = time.time()
                    delay = retry_seconds(response.headers.get("retry-after"), now, 2**index)
                    self.ledger.finish(acquired, error=reason, cooldown=now + delay)
                    if delay > 30 or index == 2:
                        raise QuotaPause(f"Groq rate limited the run (retry after {math.ceil(delay)} seconds).")
                    await asyncio.sleep(delay)
                    continue
                self.ledger.finish(acquired, error=reason)
                if response.status_code < 500:
                    raise QuotaPause(f"Groq returned {reason}. Resolve the provider error before resuming.")
            if index < 2:
                await asyncio.sleep(2**index)
        raise QuotaPause(f"Groq did not recover after retries ({reason}). Resume from the checkpoint.")
