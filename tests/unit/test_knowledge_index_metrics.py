import pytest

from services.knowledge_index_metrics import IndexCallMetrics


@pytest.mark.asyncio
async def test_metrics_use_reported_usage_and_keep_partial_usage_unknown():
    async def llm(prompt, **kwargs):
        if prompt == 'zero':
            kwargs['token_tracker'].add_usage(dict(prompt_tokens=0, completion_tokens=0, total_tokens=0))
        elif prompt != 'missing':
            kwargs['token_tracker'].add_usage(dict(prompt_tokens=11, completion_tokens=3, total_tokens=14))
        if prompt == 'fail':
            raise ValueError('synthetic failure')
        return 'unchanged response'
    metrics = IndexCallMetrics(llm)
    assert await metrics.call('reported') == 'unchanged response'
    assert metrics.summary()['llm_token_usage']['total_tokens'] == 14
    for prompt in ('missing', 'zero'):
        await metrics.call(prompt)
    with pytest.raises(ValueError):
        await metrics.call('fail')
    summary = metrics.summary()
    assert summary['llm_callback_calls'] == 4 and summary['llm_failed_calls'] == 1
    assert summary['usage_reported_calls'] == 2
    assert summary['llm_token_usage'] is None
    assert summary['reported_llm_token_usage']['total_tokens'] == 28
