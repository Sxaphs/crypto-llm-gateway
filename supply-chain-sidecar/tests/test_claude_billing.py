import pytest
from scripts.claude_rates import rates
from manager.billing import expressions


def test_claude_prices():
    rows = [dict(model=name, tier='official', purpose=purpose, price_plans=plans)
            for purpose, plans in rates().items() for name in plans]
    result = expressions(rows)
    assert len(result) == 2
    assert 'p * 4.8 + c * 24 + cc * 6 + cc1h * 9.6 + cr * 0.12' in result['claude-fable-5-2']
    assert 'p * 4.8 + c * 24 + cc * 6 + cc1h * 9.6 + cr * 0.24' in result['claude-opus-5-5']
    rows[-1]['price_plans'][rows[-1]['model']]['standard']['sale']['input'] = 5
    with pytest.raises(ValueError):
        expressions(rows)
