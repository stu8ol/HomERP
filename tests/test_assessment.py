import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from erp.database import Base
from erp.models import Product
from erp import inventory, assessment


@pytest.fixture
def db(monkeypatch):
    engine = create_engine('sqlite:///:memory:')

    @event.listens_for(engine, 'connect')
    def enable_foreign_keys(connection, record):
        connection.execute('PRAGMA foreign_keys=ON')

    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(inventory, 'SessionLocal', sessions)
    monkeypatch.setattr(assessment, 'SessionLocal', sessions)
    Base.metadata.create_all(engine)
    with sessions.begin() as session:
        session.add(Product(
            id=1, name='Lemons', physical_type='item', preferred_unit='g',
            unit_mass_g=100, unit_mass_uncertainty_g=25,
        ))
    yield sessions
    engine.dispose()


def test_assessment_warns_when_nominal_stock_covers_but_conservative_stock_does_not(db):
    bid = inventory.add_stock(1, 30, 'g', source='estimated')
    result = assessment.assess([{
        'product_id': 1, 'quantity': 0.25, 'unit': 'item'
    }])[0]
    assert result['allocations'][0]['batch_id'] == bid
    assert result['allocations'][0]['quantity'] == pytest.approx(25)
    assert result['allocations'][0]['uncertainty'] == pytest.approx(6.25)
    assert any('Low-confidence stock' in issue for issue in result['issues'])
    assert not any('±' in issue or 'g uncertainty' in issue for issue in result['issues'])


def test_assessment_does_not_warn_when_conservative_stock_is_sufficient(db):
    bid = inventory.add_stock(1, 500, 'g', source='manual', measurement_method='scale')
    result = assessment.assess([{
        'product_id': 1, 'quantity': 0.25, 'unit': 'item'
    }])[0]
    assert result['allocations'][0]['batch_id'] == bid
    assert not any('Low-confidence stock' in issue for issue in result['issues'])
