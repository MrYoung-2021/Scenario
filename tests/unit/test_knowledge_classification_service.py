import pytest

from services.knowledge_classification_service import classify_chunk
from services.knowledge_import_service import load_config


@pytest.mark.asyncio
@pytest.mark.parametrize('content,category,side', [
    ('Chinese missiles carry conventional warheads.', 'weapon', 'red'),
    ("The People's Liberation Army operates tanks.", 'weapon', 'red'),
    ('The People’s Liberation Army operates tanks.', 'weapon', 'red'),
    ("The People's\nLiberation Army operates tanks.", 'weapon', 'red'),
    ('The U.S. Army operates fighter aircraft.', 'weapon', 'blue'),
    ('France lists battalions, brigades and personnel.', 'formation', 'blue'),
    ('The United Kingdom order\nof\nbattle lists subordinate units.', 'formation', 'blue'),
    ('Japan uses an organizational-structure chart.', 'formation', 'blue'),
    ('Sea state and vegetation affect movement.', 'environment', 'unknown'),
    ('Precipitation, temperature and wind speed affect operations.', 'environment', 'unknown'),
    ('Red forces conduct combat operations.', 'task', 'red'),
    ('Blue forces coordinate fire support.', 'task', 'blue'),
    ('BLUE FORCES COORDINATE FIRE SUPPORT.', 'task', 'blue'),
    ('Side-independent air defense principles apply to both sides.', 'task', 'shared'),
    ('中国军队 operates missiles and radars.', 'weapon', 'red'),
    ('This is a side-independent terrain assessment.', 'environment', 'shared'),
])
async def test_english_and_mixed_language_classification(content, category, side):
    result = await classify_chunk({'content': content}, load_config())
    assert (result['category'], result['side']) == (category, side)


@pytest.mark.asyncio
@pytest.mark.parametrize('content,side', [
    ('Missiles are listed below. Chinese forces operate them.', 'red'),
    ('Chinese missiles target American forces.', 'red'),
    ('Missiles are used against Chinese forces.', 'unknown'),
    ('Missiles are used to counter Chinese forces.', 'unknown'),
    ('Missiles are described by referencing Chinese sources.', 'unknown'),
    ('According to Chinese reports, missiles are deployed.', 'unknown'),
    ('Missiles are listed. According to Chinese reports, they are deployed.', 'unknown'),
    ('Chinese and American missiles are compared.', 'unknown'),
    ('Our missiles allow us to respond.', 'unknown'),
    ('Chinese missiles are listed. American missiles are also listed.', 'unknown'),
])
async def test_english_subjects_opponents_and_citations(content, side):
    result = await classify_chunk({'content': content}, load_config())
    assert (result['category'], result['side']) == ('weapon', side)


@pytest.mark.asyncio
async def test_english_heading_fallback_and_word_boundaries():
    result = await classify_chunk(dict(content='The inventory is listed below.',
        location={'heading_path': ['United Kingdom', 'Weapons']}), load_config())
    assert (result['category'], result['side']) == ('weapon', 'blue')
    result = await classify_chunk({'content': 'A taskbar displays environmentalism and radargrams.'}, load_config())
    assert (result['category'], result['side']) == (None, 'unknown')


@pytest.mark.asyncio
@pytest.mark.parametrize('content,category,side', [
    ('中国军队的导弹用于对抗美军。', 'weapon', 'red'),
    ('根据美军资料，导弹射程很远。', 'weapon', 'unknown'),
    ('中国军队与美军的导弹。', 'weapon', 'unknown'),
    ('通用地形资料。', 'environment', 'shared'),
    ('中国军队的导弹用于进攻。', None, 'red'),
])
async def test_chinese_classification_and_conflict_rules_are_preserved(content, category, side):
    result = await classify_chunk(dict(content=content,
        location={'heading_path': ['编成']}), load_config())
    assert (result['category'], result['side']) == (category, side)
