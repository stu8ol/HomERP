from types import SimpleNamespace
import pytest
from erp.conversions import convert

p=SimpleNamespace(density_g_ml=.5,density_uncertainty_g_ml=.1,unit_mass_g=150,unit_mass_uncertainty_g=40)

def test_density():
    r=convert(2,'au_tsp','g',p)
    assert r['quantity']==pytest.approx(5)
    assert r['relative_uncertainty']==pytest.approx(.2)

def test_item():
    assert convert(1,'kg','item',p)['quantity']==pytest.approx(1000/150)

def test_same_dimension():
    assert not convert(1,'kg','g',p)['estimated']

def test_missing():
    with pytest.raises(ValueError): convert(5,'ml','g',SimpleNamespace(density_g_ml=None,density_uncertainty_g_ml=None,unit_mass_g=None,unit_mass_uncertainty_g=None))


def test_tin_net_mass():
    tin=SimpleNamespace(density_g_ml=None,density_uncertainty_g_ml=None,unit_mass_g=400,unit_mass_uncertainty_g=40)
    assert convert(800,'g','item',tin)['quantity']==pytest.approx(2)
    assert convert(2,'item','g',tin)['quantity']==pytest.approx(800)


def test_measured_batch_overrides_default():
    batch=SimpleNamespace(quantity_unit='item',quantity=2,mass_g=600,mass_uncertainty_g=0)
    assert convert(300,'g','item',p,batch)['quantity']==pytest.approx(1)


def test_conversion_uncertainties_are_added_linearly():
    r = convert(1, 'ml', 'item', p)
    assert r['relative_uncertainty'] == pytest.approx(0.1 / 0.5 + 40 / 150)


def test_missing_factor_uncertainty_uses_conservative_default():
    product = SimpleNamespace(
        density_g_ml=1.0, density_uncertainty_g_ml=None,
        unit_mass_g=100.0, unit_mass_uncertainty_g=None,
    )
    r = convert(100, 'g', 'item', product)
    assert r['relative_uncertainty'] == pytest.approx(0.25)
