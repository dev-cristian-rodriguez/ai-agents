"""One short model call that must come back as JSON (classify an email, parse a reminder...). Uses the Anthropic SDK
with structured outputs, so the answer always matches the schema. Long work that needs tools (browse, write files) is
a Job (jobs.py), not this.

Credentials come from the environment (ANTHROPIC_API_KEY, or an `ant auth login` profile). Tests pass a fake client.
"""
import json

DEFAULT_MODEL = "claude-opus-5-5"


class LLMError(RuntimeError):
    pass


class Refused(LLMError):
    """The model declined (safety). Retrying the same input won't help."""


class Unavailable(LLMError):
    """The API could not answer now (network, overloaded, rate limit, no credit, bad key). Worth retrying later."""


def _api_errors() -> tuple:
    try:
        import anthropic
    except ImportError:  # tests and dry runs with a fake client
        return ()
    return (anthropic.APIError,)   # base of APIStatusError and APIConnectionError


class LLM:
    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "low", client=None):
        self.model, self.effort, self._client = model, effort, client

    @property
    def client(self):
        if self._client is None:
            import anthropic  # imported here so tests and dry runs don't need the package
            self._client = anthropic.Anthropic()
        return self._client

    def json(self, system: str, prompt: str, schema: dict, max_tokens: int = 4000) -> dict:
        try:
            r = self._create(system, prompt, schema, max_tokens)
        except _api_errors() as e:
            # Agents only catch LLMError: an SDK error must not crash a pass (or loop on the same message forever).
            raise Unavailable(f"{type(e).__name__}: {str(e)[:200]}") from e
        if r.stop_reason == "refusal":
            raise Refused(getattr(r.stop_details, "category", None) or "refused")
        if r.stop_reason == "max_tokens":
            raise LLMError("answer cut off (max_tokens)")
        text = next((b.text for b in r.content if b.type == "text"), None)
        if text is None:
            raise LLMError("no text block in the answer")
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise LLMError(f"answer is not JSON: {e}") from e

    def _create(self, system, prompt, schema, max_tokens):
        # The system prompt goes first and is cached: it is the same on every call of a pass.
        return self.client.beta.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
            # If a safety classifier declines, the API retries on a fallback model inside the same call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )


def strict(properties: dict, required: list | None = None) -> dict:
    """JSON schema for structured outputs: every field required, nothing extra."""
    return {"type": "object", "properties": properties, "required": required or list(properties),
            "additionalProperties": False}
