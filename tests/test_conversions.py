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
