"""Measure native callback work using provider-reported usage only."""
import time


class ProviderUsage:
    def __init__(self):
        self.reports = 0
        self.tokens = dict(prompt_tokens=0, completion_tokens=0, total_tokens=0)

    def add_usage(self, usage: dict) -> None:
        # LightRAG can synthesize zero counters when an API omits usage.
        # Treat that as unknown, never as a free request.
        values = [usage.get(key) for key in self.tokens]
        if (any(type(value) is not int or value < 0 for value in values)
                or values[2] <= 0 or values[2] < values[0] + values[1]):
            return
        self.reports += 1
        for key, value in zip(self.tokens, values):
            self.tokens[key] += value


class IndexCallMetrics:
    def __init__(self, llm):
        self.llm = llm
        self.started = time.monotonic()
        self.calls = self.failed_calls = self.reported_calls = 0
        self.call_duration_ms = 0
        self.usage = dict(prompt_tokens=0, completion_tokens=0, total_tokens=0)

    async def call(self, prompt: str, **kwargs):
        tracker = ProviderUsage()
        started = time.monotonic()
        self.calls += 1
        try:
            return await self.llm(prompt, **{**kwargs, 'token_tracker': tracker})
        except BaseException:
            self.failed_calls += 1
            raise
        finally:
            self.call_duration_ms += round((time.monotonic() - started) * 1000)
            if tracker.reports:
                self.reported_calls += 1
                for key, value in tracker.tokens.items():
                    self.usage[key] += value

    def summary(self) -> dict:
        complete = self.reported_calls == self.calls
        return dict(duration_ms=round((time.monotonic() - self.started) * 1000),
            llm_callback_calls=self.calls, llm_failed_calls=self.failed_calls,
            llm_call_duration_ms=self.call_duration_ms, usage_reported_calls=self.reported_calls,
            llm_token_usage=dict(self.usage) if complete else None,
            reported_llm_token_usage=dict(self.usage) if self.reported_calls else None,
            token_usage_scope='llm_callbacks_only')
