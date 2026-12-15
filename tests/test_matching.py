import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from erp.database import Base
from erp.models import Product
from erp import matching

@pytest.fixture
def db(monkeypatch):
    engine=create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    sessions=sessionmaker(bind=engine)
    monkeypatch.setattr(matching,'SessionLocal',sessions)
    with sessions.begin() as s:
        s.add_all([Product(id=1,name='Tomato paste'),Product(id=2,name='Spring onions'),Product(id=3,name='Rigatoni')])
    yield
    engine.dispose()

def test_alias(db):
    aid=matching.save_alias('Scallions',2)
    assert matching.match_ingredients(['SCALLIONS'],use_ai=False)[0]['product_id']==2
    assert matching.list_aliases()[0]['confirmed']
    with pytest.raises(ValueError): matching.save_alias('scallions',1)
    matching.delete_alias(aid)
    assert not matching.list_aliases()

def test_exact_and_fuzzy(db):
    rows=matching.match_ingredients(['Tomato Paste','Tomatoe paste'],use_ai=False)
    assert rows[0]['needs_review'] is False
    assert rows[1]['method']=='fuzzy' and rows[1]['needs_review']

def test_ai_batch(db):
    def fake(task,instructions,payload,schema):
        assert len(payload['ingredients'])==2
        return {'matches':[{'index':0,'product_id':2,'relationship':'alias','reason':'synonym'},{'index':1,'product_id':3,'relationship':'substitution','reason':'different pasta'}]}
    rows=matching.match_ingredients(['Scallions','Spaghetti'],ai_request=fake)
    assert all(r['needs_review'] for r in rows)
    assert rows[1]['relationship']=='substitution'
    assert not matching.list_aliases()

def test_invalid_id(db):
    with pytest.raises(ValueError):
        matching.match_ingredients(['Scallions'],ai_request=lambda *a:{'matches':[{'index':0,'product_id':999,'relationship':'alias','reason':'bad'}]})
