import math

import pytest
from pint.errors import DimensionalityError
from sqlalchemy import create_engine, event, select, func
from sqlalchemy.orm import sessionmaker

from erp.database import Base
from erp.models import Product, Batch, Transaction
from erp import inventory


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
