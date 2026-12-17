import math

import pytest
from pint.errors import DimensionalityError
from sqlalchemy import create_engine, event, select, func
from sqlalchemy.orm import sessionmaker

from erp.database import Base
from erp.models import Product, Batch, Transaction
from erp import inventory, shopping


@pytest.fixture
def db(monkeypatch):
    engine = create_engine('sqlite:///:memory:')

    @event.listens_for(engine, 'connect')
    def enable_foreign_keys(connection, record):
        connection.execute('PRAGMA foreign_keys=ON')

    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(inventory, 'SessionLocal', sessions)
    try:
        Base.metadata.create_all(engine)
        with sessions.begin() as session:
            session.add_all([
                Product(id=1, name='Cucumber', physical_type='item',
                        preferred_unit='item', unit_mass_g=150,
                        default_storage='fridge'),
                Product(id=2, name='Flour', physical_type='powder',
                        preferred_unit='g'),
                Product(id=3, name='Olive oil', physical_type='liquid',
                        preferred_unit='ml', density_g_ml=0.91),
                Product(id=4, name='Unknown liquid', physical_type='liquid',
                        preferred_unit='ml'),
            ])
        yield sessions
    finally:
        engine.dispose()


def snapshot(db, batch_id):
    with db() as session:
        batch = session.get(Batch, batch_id)
        return batch.quantity, batch.mass_g


def history(db, batch_id):
    with db() as session:
        return session.scalars(select(Transaction).where(
            Transaction.batch_id == batch_id
        ).order_by(Transaction.id)).all()


def counts(db):
    with db() as session:
        return tuple(session.scalar(select(func.count()).select_from(model))
                     for model in (Batch, Transaction))


def test_add_stock(db):
    bid = inventory.add_stock(1, 6, 'item')
    assert snapshot(db, bid) == (6, 900)
    assert counts(db) == (1, 1)
    t, = history(db, bid)
    assert (t.transaction_type, t.quantity_before, t.quantity_after,
            t.quantity_delta, t.quantity_unit) == ('add', 0, 6, 6, 'item')
    assert (t.mass_before_g, t.mass_after_g) == (0, 900)
    with db() as session:
        assert session.get(Batch, bid).storage_location == 'fridge'


@pytest.mark.parametrize('operation,amount,expected,kind', [
    (inventory.consume_stock, 2, 4, 'consume'),
    (inventory.discard_stock, 1, 5, 'discard'),
    (inventory.correct_stock, 8, 8, 'correct'),
    (inventory.correct_stock, 0, 0, 'correct'),
    (inventory.consume_stock, 6, 0, 'consume'),
])
def test_change_stock(db, operation, amount, expected, kind):
    bid = inventory.add_stock(1, 6, 'item')
    assert operation(bid, amount, 'item', note='Test') == expected
    assert snapshot(db, bid) == (expected, expected * 150)
    assert counts(db) == (1, 2)
    t = history(db, bid)[-1]
    assert (t.transaction_type, t.quantity_before, t.quantity_after,
            t.quantity_delta) == (kind, 6, expected, expected - 6)
    assert (t.mass_before_g, t.mass_after_g) == (900, expected * 150)
    assert t.note == 'Test'


def test_separate_batches(db):
    a = inventory.add_stock(1, 2, 'item')
    b = inventory.add_stock(1, 4, 'item')
    assert a != b
    inventory.consume_stock(a, 1, 'item')
    assert snapshot(db, a) == (1, 150)
    assert snapshot(db, b) == (4, 600)


def test_unit_conversion(db):
    bid = inventory.add_stock(2, 1, 'kg')
    inventory.consume_stock(bid, 200, 'g')
    assert snapshot(db, bid) == pytest.approx((0.8, 800))
    assert history(db, bid)[-1].quantity_delta == pytest.approx(-0.2)


def test_density_conversion(db):
    bid = inventory.add_stock(3, 500, 'ml')
    assert snapshot(db, bid) == pytest.approx((500, 455))


def test_unknown_density(db):
    bid = inventory.add_stock(4, 500, 'ml')
    assert snapshot(db, bid) == (500, None)


@pytest.mark.parametrize('amount', [-1, 0, math.nan, math.inf, -math.inf])
def test_invalid_add(db, amount):
    with pytest.raises(ValueError):
        inventory.add_stock(1, amount, 'item')
    assert counts(db) == (0, 0)


@pytest.mark.parametrize('amount', [-1, 0, 7, math.nan, math.inf])
def test_invalid_consume(db, amount):
    bid = inventory.add_stock(1, 6, 'item')
    with pytest.raises(ValueError):
        inventory.consume_stock(bid, amount, 'item')
    assert snapshot(db, bid) == (6, 900)
    assert counts(db) == (1, 1)


def test_unknown_product(db):
    with pytest.raises(ValueError):
        inventory.add_stock(999, 1, 'item')
    assert counts(db) == (0, 0)


def test_unknown_batch(db):
    with pytest.raises(ValueError):
        inventory.consume_stock(999, 1, 'item')
    assert counts(db) == (0, 0)


def test_incompatible_units(db):
    bid = inventory.add_stock(2, 1000, 'g')
    with pytest.raises(DimensionalityError):
        inventory.consume_stock(bid, 100, 'ml')
    assert snapshot(db, bid) == (1000, 1000)
    assert counts(db) == (1, 1)


def test_history_reconciles(db):
    bid = inventory.add_stock(1, 6, 'item')
    inventory.consume_stock(bid, 2, 'item')
    inventory.discard_stock(bid, 1, 'item')
    inventory.correct_stock(bid, 5, 'item')
    rows = history(db, bid)
    assert len(rows) == 4
    assert sum(t.quantity_delta for t in rows) == snapshot(db, bid)[0]
    for previous, current in zip(rows, rows[1:]):
        assert previous.quantity_after == current.quantity_before
        assert previous.mass_after_g == current.mass_before_g


def test_atomic_rollback(db):
    bid = inventory.add_stock(1, 6, 'item')

    def fail_insert(mapper, connection, target):
        raise RuntimeError('Simulated transaction insert failure')

    event.listen(Transaction, 'before_insert', fail_insert)
    try:
        with pytest.raises(RuntimeError, match='Simulated transaction'):
            inventory.consume_stock(bid, 2, 'item')
    finally:
        event.remove(Transaction, 'before_insert', fail_insert)
    assert snapshot(db, bid) == (6, 900)
    assert counts(db) == (1, 1)


@pytest.mark.parametrize('unit', ['second', 'meter', 'kelvin'])
def test_invalid_inventory_dimension(db, unit):
    with pytest.raises(ValueError):
        inventory.add_stock(1, 2, unit)
    assert counts(db) == (0, 0)


def test_package_history(db):
    from datetime import date
    bid = inventory.add_stock(1, 2, 'item', is_opened=False)
    assert inventory.set_package_status(bid, True, date.today())
    assert not inventory.set_package_status(bid, True, date.today())
    a, t = history(db, bid)
    assert a.state_before is None and a.state_after['is_opened'] is False
    assert t.transaction_type == 'open' and t.quantity_delta == 0
    assert t.state_before['is_opened'] is False
    assert t.state_after['opened_on'] == date.today().isoformat()
    inventory.consume_stock(bid, 1, 'item')
    assert history(db, bid)[-1].state_before == t.state_after
    assert inventory.set_package_status(bid, None)
    assert history(db, bid)[-1].transaction_type == 'package_status'


def test_atomic_product_creation(db):
    bid = inventory.create_product_with_stock('  White   grapes ', 200, 'g', is_opened=True)
    with db() as session:
        assert session.get(Batch, bid).product.name == 'White grapes'
    with pytest.raises(ValueError):
        inventory.create_product_with_stock('white grapes', 100, 'g')
    with pytest.raises(ValueError):
        inventory.create_product_with_stock('Invalid product', 0, 'g')
    with db() as session:
        assert session.scalar(select(Product).where(Product.name == 'Invalid product')) is None
    assert counts(db) == (1, 1)


def test_invalid_package_date(db):
    from datetime import date
    with pytest.raises(ValueError):
        inventory.add_stock(1, 2, 'item', is_opened=False, opened_on=date.today())
    assert counts(db) == (0, 0)


def test_move_whole_batch(db):
    from datetime import date
    bid = inventory.add_stock(2, 1000, 'g', storage_location='freezer')
    assert inventory.move_stock(bid, 1000, 'g', 'fridge', date(2027, 1, 1)) == bid
    assert snapshot(db, bid) == (1000, 1000)
    t = history(db, bid)[-1]
    assert t.transaction_type == 'move' and t.quantity_delta == 0
    assert t.state_before['storage_location'] == 'freezer'
    assert t.state_after['expiry_date'] == '2027-01-01'


def test_move_partial_batch(db):
    bid = inventory.add_stock(2, 1000, 'g', storage_location='freezer')
    target = inventory.move_stock(bid, 300, 'g', 'fridge')
    assert snapshot(db, bid) == (700, 700)
    assert snapshot(db, target) == (300, 300)
    assert history(db, bid)[-1].quantity_delta == -300
    assert history(db, target)[-1].quantity_delta == 300
    with pytest.raises(ValueError):
        inventory.move_stock(bid, 800, 'g', 'fridge')
    assert snapshot(db, bid) == (700, 700)


def test_uncertainty_initialised_from_measurement_method(db):
    bid = inventory.add_stock(2, 500, 'g', measurement_method='scale')
    with db() as session:
        batch = session.get(Batch, bid)
        assert batch.quantity_uncertainty == pytest.approx(10)
        assert batch.mass_uncertainty_g == pytest.approx(10)


def test_counted_items_have_no_counting_uncertainty_but_mass_conversion_does(db):
    bid = inventory.add_stock(1, 4, 'item')
    with db() as session:
        batch = session.get(Batch, bid)
        assert batch.quantity_uncertainty == pytest.approx(0)
        # No product-specific uncertainty was supplied, so the conversion
        # fallback is 25% of the 150 g average item mass.
        assert batch.mass_uncertainty_g == pytest.approx(150)


def test_transaction_uncertainty_accumulates_linearly_and_is_audited(db):
    bid = inventory.add_stock(2, 500, 'g', measurement_method='scale')
    inventory.consume_stock(bid, 25, 'g', uncertainty=6.25, source='cook')
    with db() as session:
        batch = session.get(Batch, bid)
        assert batch.quantity == pytest.approx(475)
        assert batch.quantity_uncertainty == pytest.approx(16.25)
        assert batch.mass_uncertainty_g == pytest.approx(16.25)
        tx = history(db, bid)[-1]
        assert tx.quantity_uncertainty_before == pytest.approx(10)
        assert tx.quantity_uncertainty_after == pytest.approx(16.25)
        assert tx.quantity_uncertainty_delta == pytest.approx(6.25)
        assert tx.mass_uncertainty_before_g == pytest.approx(10)
        assert tx.mass_uncertainty_after_g == pytest.approx(16.25)
        assert tx.mass_uncertainty_delta_g == pytest.approx(6.25)


def test_stocktake_correction_resets_accumulated_uncertainty(db):
    bid = inventory.add_stock(2, 500, 'g', measurement_method='scale')
    inventory.consume_stock(bid, 25, 'g', uncertainty=6.25, source='cook')
    inventory.correct_stock(bid, 100, 'g', measurement_method='scale')
    with db() as session:
        batch = session.get(Batch, bid)
        assert batch.quantity == pytest.approx(100)
        assert batch.quantity_uncertainty == pytest.approx(2)
        assert batch.mass_uncertainty_g == pytest.approx(2)
        tx = history(db, bid)[-1]
        assert tx.quantity_uncertainty_before == pytest.approx(16.25)
        assert tx.quantity_uncertainty_after == pytest.approx(2)
        assert tx.quantity_uncertainty_delta == pytest.approx(-14.25)


def test_partial_move_splits_uncertainty_without_losing_it(db):
    bid = inventory.add_stock(2, 1000, 'g', measurement_method='scale')
    target = inventory.move_stock(bid, 300, 'g', 'fridge')
    with db() as session:
        source_batch = session.get(Batch, bid)
        target_batch = session.get(Batch, target)
        assert source_batch.quantity_uncertainty == pytest.approx(14)
        assert target_batch.quantity_uncertainty == pytest.approx(6)
        assert source_batch.quantity_uncertainty + target_batch.quantity_uncertainty == pytest.approx(20)


def test_consuming_all_stock_resets_remaining_uncertainty_to_zero(db):
    bid = inventory.add_stock(2, 100, 'g', measurement_method='scale')
    inventory.consume_stock(bid, 100, 'g', uncertainty=2, source='cook')
    with db() as session:
        batch = session.get(Batch, bid)
        assert batch.quantity == 0
        assert batch.quantity_uncertainty == 0
        assert batch.mass_uncertainty_g == 0


def test_legacy_uncertainty_initialisation_only_fills_null_values(db):
    bid = inventory.add_stock(2, 100, 'g', measurement_method='scale')
    with db.begin() as session:
        batch = session.get(Batch, bid)
        batch.quantity_uncertainty = None
        batch.mass_uncertainty_g = None
    assert inventory.initialise_legacy_uncertainties() == 1
    with db() as session:
        batch = session.get(Batch, bid)
        assert batch.quantity_uncertainty == pytest.approx(2)
        assert batch.mass_uncertainty_g == pytest.approx(2)
    assert inventory.initialise_legacy_uncertainties() == 0


def test_product_measurement_profile_overrides_default(db):
    with db.begin() as session:
        product = session.get(Product, 2)
        product.measurement_uncertainty = {'scale': 0.03, 'measuring_spoon': 0.32}
    with db() as session:
        product = session.get(Product, 2)
        assert inventory.measurement_uncertainty_fraction(product, 'scale') == pytest.approx(0.03)
        assert inventory.measurement_uncertainty_fraction(product, 'measuring_spoon') == pytest.approx(0.32)
        assert inventory.measurement_uncertainty_fraction(product, 'counted') == 0


def test_product_specific_spoon_uncertainty_is_used(db):
    with db.begin() as session:
        salt = session.get(Product, 2)
        salt.measurement_uncertainty = {'measuring_spoon': 0.30}
    bid = inventory.add_stock(2, 10, 'g', measurement_method='measuring_spoon')
    with db() as session:
        batch = session.get(Batch, bid)
        assert batch.quantity_uncertainty == pytest.approx(3)
        assert batch.mass_uncertainty_g == pytest.approx(3)


@pytest.mark.parametrize('remove', [inventory.consume_stock, inventory.discard_stock])
def test_empty_batch_preserves_final_measurement(db, remove):
    bid = inventory.add_stock(2, 500, 'g', measurement_method='scale')
    remove(bid, 500, 'g', uncertainty=5)
    added, removed = history(db, bid)
    assert added.quantity_uncertainty_introduced == 10
    assert removed.quantity_uncertainty_before == 10
    assert removed.quantity_uncertainty_introduced == 5
    assert removed.mass_uncertainty_introduced_g == 5
    assert removed.quantity_uncertainty_delta == -10
    assert removed.quantity_uncertainty_after == 0


def test_stocktake_preserves_measurement_separately(db):
    bid = inventory.add_stock(2, 500, 'g', measurement_method='scale')
    inventory.correct_stock(bid, 100, 'g', measurement_method='scale')
    correction = history(db, bid)[-1]
    assert correction.quantity_uncertainty_introduced == 2
    assert correction.quantity_uncertainty_delta == -8


@pytest.mark.parametrize('amounts,required,expected', [
    ([500], 485, 'stock_check'),
    ([500], 500, 'stock_check'),
    ([250, 250], 485, 'stock_check'),
    ([500, 100], 485, None),
    ([500], 700, 'recipe'),
])
def test_shopping_checks(db, monkeypatch, amounts, required, expected):
    monkeypatch.setattr(shopping, 'SessionLocal', db)
    monkeypatch.setattr(shopping, 'get_recipe', lambda rid: {'ingredients': [
        dict(ingredient_name='Flour', quantity=required, quantity_unit='g')]})
    monkeypatch.setattr(shopping, 'match_ingredients', lambda rows: [
        dict(product_id=2, relationship='identity')])
    monkeypatch.setattr(shopping, 'suggest_alternatives', lambda *args: {})
    for amount in amounts:
        inventory.add_stock(2, amount, 'g', measurement_method='scale')
    for _ in range(2):
        shopping.generate([(1, 1)])
    rows = shopping.list_items()
    assert [row.source for row in rows] == ([expected] if expected else [])
    if expected == 'stock_check':
        assert shopping.department_groups() == ([], [])
        assert rows[0].quantity == required
        shopping.resolve(rows[0].id, 'delete')
        assert not shopping.list_items()
    elif expected == 'recipe':
        assert rows[0].quantity == pytest.approx(210)
