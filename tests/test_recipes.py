import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from erp.database import Base
from erp import recipes


def test_edit_preserves_recipe_id_and_count(monkeypatch):
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    monkeypatch.setattr(recipes, 'SessionLocal', sessionmaker(bind=engine))
    data = {'name': 'Test recipe', 'servings': 2, 'ingredients': [
        {'ingredient_name': 'Paprika', 'quantity': 5, 'quantity_unit': 'ml'}]}
    rid = recipes.create_recipe(data)
    data['ingredients'][0]['quantity'] = 10
    assert recipes.create_recipe(data, rid) == rid
    assert [r['id'] for r in recipes.list_recipes()] == [rid]
    assert recipes.get_recipe(rid)['ingredients'][0]['quantity'] == 10
    assert len(recipes.get_recipe(rid)['ingredients']) == 1
    data['ingredients'][0]['quantity'] = -1
    with pytest.raises(ValueError):
        recipes.create_recipe(data, rid)
    assert recipes.get_recipe(rid)['ingredients'][0]['quantity'] == 10
    engine.dispose()
