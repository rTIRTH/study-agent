"""Talks to Gemini. Waits and retries on rate limits so no work is lost."""
import re
import time
from dataclasses import dataclass
from typing import Optional


class FatalAPIError(Exception):
    """Something only the user can fix (bad API key, wrong model name)."""


@dataclass
class Result:
    text: str
    truncated: bool  # True if Gemini ran out of output space and the answer was cut off


def _fmt(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60} min {seconds % 60} s" if seconds >= 60 else f"{seconds} s"


def _sleep(seconds: float, why: str) -> None:
    print(f"   ... waiting {_fmt(seconds)} ({why}). Ctrl+C stops; progress is saved.", flush=True)
    end = time.time() + seconds
    next_note = time.time() + 300
    while time.time() < end:
        time.sleep(1)
        if time.time() >= next_note:
            print(f"   ... still waiting, about {_fmt(end - time.time())} left.", flush=True)
            next_note += 300


def rate_wait(message: str, hits: int) -> float:
    """How long to wait after a 'too many requests' error."""
    delay = re.search(r"retryDelay\W+(\d+(?:\.\d+)?)s", message)
    server_hint = float(delay.group(1)) if delay else None
    if re.search(r"per ?day|daily", message, re.I):
        return max(1800.0, (server_hint or 0) + 5)  # daily quota: check again every 30 min
    if server_hint is not None:
        return server_hint + 5
    return [70, 180, 600, 1800][min(hits - 1, 3)]


class GeminiClient:
    def __init__(self, cfg):
        from google import genai  # imported here so other tools work without the package
        self.genai = genai
        self.client = genai.Client(api_key=cfg.api_key)
        self.model = cfg.model
        self.temperature = cfg.temperature
        self.max_output_tokens = cfg.max_output_tokens

    def generate(self, system_text: str, pdf_bytes: Optional[bytes], user_text: str) -> Result:
        from google.genai import errors, types

        parts = []
        if pdf_bytes:
            parts.append(types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"))
        parts.append(user_text)

        def build_config():
            kwargs = dict(system_instruction=system_text,
                          max_output_tokens=self.max_output_tokens)
            if self.temperature is not None:  # newer models may not accept it
                kwargs["temperature"] = self.temperature
            return types.GenerateContentConfig(**kwargs)

        config = build_config()

        rate_hits = 0
        transient = 0
        while True:
            try:
                resp = self.client.models.generate_content(
                    model=self.model, contents=parts, config=config)
                return self._parse(resp)
            except errors.APIError as e:
                code = getattr(e, "code", None)
                msg = str(e)
                if code == 429 and re.search(r"limit:\s*0\b", msg):
                    raise FatalAPIError(
                        f"Model '{self.model}' has no free quota on your account (Google reports a "
                        "limit of 0). Run 'python agent.py --models', pick another model and set "
                        "GEMINI_MODEL in .env.")
                if code == 429:
                    rate_hits += 1
                    _sleep(rate_wait(msg, rate_hits), "Gemini limit reached")
                    continue
                if code in (401, 403) or (code == 400 and "API key" in msg):
                    raise FatalAPIError("Gemini rejected your API key. Check GEMINI_API_KEY in .env "
                                        "(and that the key is allowed to use the Gemini API).")
                if code == 404:
                    raise FatalAPIError(f"Model '{self.model}' was not found. Open Google AI Studio, "
                                        "pick a current model name, and set GEMINI_MODEL in .env.")
                if code == 400 and "temperature" in msg.lower() and self.temperature is not None:
                    print("   (This model does not accept a temperature setting; continuing without it.)")
                    self.temperature = None
                    config = build_config()
                    continue
                if code is not None and code < 500:
                    raise  # a real problem with this request; the caller decides what to do
                err = f"Gemini server problem ({code})"
            except FatalAPIError:
                raise
            except Exception as e:  # network dropped, timeout, etc.
                err = f"network problem ({type(e).__name__})"

            transient += 1
            if transient > 5:
                raise RuntimeError(f"Gave up after repeated {err}.")
            _sleep(15 * transient, err)

    def list_models(self):
        """Names of the Gemini models this API key can call."""
        names = []
        for m in self.client.models.list():
            actions = getattr(m, "supported_actions", None) or []
            if not actions or "generateContent" in actions:
                names.append(str(m.name).replace("models/", ""))
        return sorted(n for n in names if "gemini" in n)

    @staticmethod
    def _parse(resp) -> Result:
        try:
            text = resp.text or ""
        except Exception:
            text = ""
        truncated = False
        try:
            truncated = "MAX_TOKENS" in str(resp.candidates[0].finish_reason)
        except Exception:
            pass
        return Result(text=text, truncated=truncated)
