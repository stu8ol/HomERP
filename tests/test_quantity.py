import numpy as np
import pytest
from pint.errors import DimensionalityError
from erp.quantity import Q, fmt, extract_values, nearest_quantity


def test_mass_arithmetic():
    assert (Q(1.5, 'kg') - Q(250, 'g')).to('g').magnitude == pytest.approx(1250)
    assert Q(Q(1, 'kg'), 'g').magnitude == pytest.approx(1000)


def test_dimensions():
    with pytest.raises(DimensionalityError):
        Q(1, 'g') + Q(1, 'ml')
    with pytest.raises(DimensionalityError):
        Q(1, 'item').to('portion')
    assert (Q(6, 'item') * Q(150, 'g/item')).to('g').magnitude == 900
    assert (Q(500, 'ml') * Q(.91, 'g/ml')).to('g').magnitude == pytest.approx(455)


@pytest.mark.parametrize('unit,ml', [('au_tsp', 5), ('au_tbsp', 20), ('au_cup', 250)])
def test_cooking_units(unit, ml):
    assert Q(1, unit).to('ml').magnitude == pytest.approx(ml)


def test_arrays():
    q = Q([100, 200, 300], 'g')
    assert len(q) == 3
    assert q[1].magnitude == 200
    assert q.sum().magnitude == 600
    assert q.mean().magnitude == 200
    assert q.min().magnitude == 100
    assert q.max().magnitude == 300
    np.testing.assert_allclose((q * np.array([1, 2, 3])).magnitude, [100, 400, 900])
    np.testing.assert_allclose((np.array([1, 2, 3]) * q).magnitude, [100, 400, 900])
    assert '[100 200 300]' in fmt(q)
    assert Q([[1, 2], [3, 4]], 'g').sum(axis=0).magnitude.tolist() == [4, 6]
    with pytest.raises(TypeError):
        Q(1, 'g')[0]


def test_extract():
    np.testing.assert_allclose(extract_values([Q(1, 'kg'), Q(250, 'g')], preferred_unit='g').magnitude, [1000, 250])
    with pytest.raises(ValueError):
        extract_values([])
    assert len(extract_values([], preferred_unit='g')) == 0


def test_nearest():
    options = Q([100, 250, 500], 'g')
    nearest, info = nearest_quantity(options, Q(.24, 'kg'))
    assert nearest.magnitude == 250
    assert info['idx'] == 1 and info['warning'] == 0
    assert nearest_quantity(options, Q(1, 'kg'))[1]['warning'] == 1
    assert nearest_quantity(options, Q(1, 'g'))[1]['warning'] == -1


def test_comparisons_and_powers():
    assert Q(1, 'kg') > Q(500, 'g')
    assert Q(1, 'kg') == Q(1000, 'g')
    assert (Q(4, 'm') ** Q(50, 'percent')).magnitude == pytest.approx(2)
