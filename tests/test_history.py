from uuid import uuid4
import pytest
from sqlalchemy import create_engine, select, event
from sqlalchemy.orm import sessionmaker
from erp import history, inventory, assessment, cooking, shopping
from erp.database import Base
from erp.models import Product, Recipe, Batch, Transaction


@pytest.fixture
def db(monkeypatch):
    engine = create_engine('sqlite://')
    @event.listens_for(engine, 'connect')
    def foreign_keys(conn, _):
        conn.execute('PRAGMA foreign_keys=ON')
    sessions = sessionmaker(bind=engine)
    for module in (inventory, assessment, cooking, shopping):
        monkeypatch.setattr(module, 'SessionLocal', sessions)
    Base.metadata.create_all(engine)
    with sessions.begin() as s:
        s.add(Product(id=1, name='Rice', preferred_unit='g', physical_type='powder'))
        s.add(Recipe(id=1, name='Rice bowl'))
    inventory.add_stock(1, 500, 'g')
    monkeypatch.setattr(shopping, 'match_ingredients', lambda rows: [
        dict(product_id=1, relationship='identity')])
    monkeypatch.setattr(shopping, 'get_recipe', lambda rid: dict(ingredients=[
        dict(ingredient_name='Rice', quantity=485, quantity_unit='g')]))
    monkeypatch.setattr(shopping, 'suggest_alternatives', lambda *args: {})
    yield sessions
    engine.dispose()


def check():
    return assessment.assess([dict(product_id=1, quantity=485, unit='g')])[0]['history_id']


def test_no_warning_and_unmatched_are_logged(db):
    rows = [dict(product_id=p, quantity=50, unit='g') for p in (1, None)]
    assessment.assess(rows, 'plan', 1)
    with db() as s:
        assert s.scalar(select(history.Assessment)).context_id == 'plan'
        assert sorted(s.scalars(select(history.Item.decision))) == ['enough', 'review']


def test_measured_zero_preserves_original_snapshot(db):
    item = check()
    with db.begin() as s:
        history.measure(s, item, 1, 0)
    with db() as s:
        assert s.get(Batch, 1).quantity == 0
        original = s.get(history.Item, item).prediction['batches'][0]
        assert original['quantity'] == 500
        assert original['quantity_uncertainty'] == 10
        e = s.scalar(select(history.Event))
        assert e.item_id == item and e.details['measured'] == 0
        assert s.get(Transaction, e.details['transaction_id']).quantity_before == 500


def test_stale_stocktake_cannot_overwrite_consumption(db):
    item = check()
    inventory.consume_stock(1, 10, 'g')
    with pytest.raises(ValueError), db.begin() as s:
        history.measure(s, item, 1, 500)
    with db() as s:
        assert s.get(Batch, 1).quantity == 490
        assert not s.scalar(select(history.Event))


def test_list_replacement_and_clear_keep_decisions(db):
    shopping.generate([(1, 1)])
    row = shopping.list_items()[0]
    shopping.generate([(1, 2)])
    shopping.clear()
    with db() as s:
        original = s.get(history.Item, row.history_id)
        assert original.result['name'] == 'Rice'
        assert original.prediction['allocations'][0]['available'] == 500
        assert set(s.scalars(select(history.Item.decision))) == {'check', 'buy'}
        assert set(s.scalars(select(history.Event.kind))) == {'list_replaced', 'list_cleared'}


def test_shopping_with_no_shortage(db):
    shopping.generate([(1, 0.5)])
    assert not shopping.list_items()
    with db() as s:
        assert s.scalar(select(history.Item)).decision == 'enough'


def test_trip_does_not_change_stock(db):
    shopping.generate([(1, 2)])
    row = shopping.list_items()[0]
    shopping.resolve(row.id, 'toggle', trip='test')
    shopping.finish_trip('test')
    shopping.finish_trip('test')
    shopping.clear()
    with db() as s:
        assert s.get(Batch, 1).quantity == 500
        assert s.get(history.Trip, 'test').items[0]['item_id'] == row.history_id
        assert list(s.scalars(select(history.Event.kind))).count('trip_finished') == 1


def test_cook_rollback_and_actual_consumption(db):
    token = str(uuid4())
    row = assessment.assess([dict(product_id=1, quantity=50, unit='g')], token, 1)[0]
    with pytest.raises(ValueError):
        cooking.execute(1, row['allocations']*2, [], token)
    with db() as s:
        assert not s.scalar(select(history.Event))
        assert s.get(Batch, 1).quantity == 500
    cooking.execute(1, row['allocations'], [], token, [row['history_id']])
    with db() as s:
        e = s.scalar(select(history.Event))
        assert e.kind == 'cooked' and e.context_id == token
        assert e.details['item_ids'] == [row['history_id']]
        assert s.get(Batch, 1).quantity == 450
