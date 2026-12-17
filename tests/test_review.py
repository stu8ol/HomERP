from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from erp.database import Base
from erp.models import Product, ProductReview
from erp import review


def test_review_enriches_measurement_uncertainty_profile(monkeypatch):
    engine = create_engine('sqlite:///:memory:')
    sessions = sessionmaker(bind=engine)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(review, 'engine', engine)
    monkeypatch.setattr(review, 'SessionLocal', sessions)
    with sessions.begin() as session:
        session.add(Product(id=1, name='Salt', preferred_unit='g'))

    calls = []

    def requester(task, prompt, payload, schema):
        calls.append((task, prompt, payload, schema))
        row = {
            'id': 1,
            'density_g_ml': None,
            'density_uncertainty_g_ml': None,
            'unit_mass_g': None,
            'unit_mass_uncertainty_g': None,
            'measurement_uncertainty_scale': 0.02,
            'measurement_uncertainty_measuring_jug': 0.05,
            'measurement_uncertainty_measuring_spoon': 0.30,
            'measurement_uncertainty_estimated': 0.40,
            'reason': 'Salt is more variable when measured by spoon than by scale.',
        }
        return {'products': [row]}

    result = review.review_inventory(requester=requester)
    assert result[0]['measurement_uncertainty']['measuring_spoon'] == 0.30
    assert 'measurement_uncertainty_measuring_spoon' in calls[0][3]['properties']['products']['items']['required']
    with sessions() as session:
        product = session.get(Product, 1)
        assert product.measurement_uncertainty == {
            'scale': 0.02,
            'measuring_jug': 0.05,
            'measuring_spoon': 0.30,
            'estimated': 0.40,
        }
        review_row = session.get(ProductReview, 1)
        assert review_row is not None

    # Identical product state and prompt should be served from the review cache.
    review.review_inventory(requester=requester)
    assert len(calls) == 1
    engine.dispose()
