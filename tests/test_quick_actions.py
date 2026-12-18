from datetime import date, timedelta
import pytest
from flask import Flask
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from erp import history, planner, shopping
from erp.models import Product, Batch
from erp.database import Base


@pytest.fixture
def db(monkeypatch):
    engine = create_engine('sqlite://')
    sessions = sessionmaker(bind=engine)
    Base.metadata.create_all(engine)
    for module in (planner,shopping):
        monkeypatch.setattr(module,'SessionLocal',sessions)
    with sessions.begin() as s:
        s.add(Product(id=1,name='Milk',preferred_unit='ml'))
        s.add(shopping.ShoppingItem(id=1,name='Milk',product_id=1,source='stock_check',
                                    quantity=1500,unit='ml',checked=False))
    yield sessions
    engine.dispose()


@pytest.mark.parametrize('qty,expected', [('',None),('250',250)])
def test_promote(db,qty,expected):
    shopping.resolve(1,'promote',qty)
    row, = shopping.list_items()
    assert (row.name,row.source,row.checked,row.quantity)==('Milk','manual',False,expected)
    assert row.unit==('ml' if expected else None)
    with pytest.raises(ValueError):
        shopping.resolve(1,'promote')
    with pytest.raises(ValueError):
        shopping.resolve(1,'enough')
    with db() as s:
        event=s.scalar(select(history.Event))
        assert event.kind=='check_added' and event.details['original']['quantity']==1500
        assert not s.scalar(select(Batch))


def test_enough(db):
    shopping.resolve(1,'enough')
    assert not shopping.list_items()
    with db() as s:
        assert s.scalar(select(history.Event.kind))=='dismissed'
        assert not s.scalar(select(Batch))


def test_reset_scope(db):
    app=Flask(__name__)
    app.secret_key='test'
    app.register_blueprint(planner.planner)
    client=app.test_client()
    start=date(2026,12,30)
    days=[start+timedelta(days=i) for i in range(-1,6)]
    with db.begin() as s:
        for day in days:
            s.add(planner.Entry(day=day,slot='Lunch',amount=1,product_id=1,unit='ml'))
    client.post('/plan?start=2026-12-30',data=dict(action='reset',start='2026-12-31'))
    with db() as s:
        assert sorted(s.scalars(select(planner.Entry.day)))==days
    client.post('/plan?start=2026-12-30',data=dict(action='reset',start=str(start)))
    with db() as s:
        assert sorted(s.scalars(select(planner.Entry.day)))==[days[0],days[-1]]
        assert s.get(Product,1) and s.get(shopping.ShoppingItem,1)
