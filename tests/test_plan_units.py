from datetime import date
from uuid import uuid4
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from erp import assessment, shopping, inventory, planner, matching, recipes, cooking, conversions
from erp.database import Base
from erp.models import Product, Batch


@pytest.fixture
def db(monkeypatch):
    engine = create_engine('sqlite://')
    sessions = sessionmaker(bind=engine)
    for module in (assessment, shopping, inventory, planner, matching, recipes, cooking, conversions):
        monkeypatch.setattr(module, 'SessionLocal', sessions)
    monkeypatch.setattr(shopping,'suggest_alternatives',lambda *a:{})
    Base.metadata.create_all(engine)
    for name in ('Lite milk','Skimmed milk','Oat milk'):
        inventory.create_product(name,'ml')
    yield sessions
    engine.dispose()


def porridge():
    return recipes.create_recipe(dict(name='Porridge',ingredients=[
        dict(ingredient_name='Milk, lite',quantity=300,quantity_unit='g')]))


def test_milk_shopping_and_display(db):
    bid = inventory.add_stock(1,1900,'ml')
    rid = porridge()
    rows = recipes.get_recipe(rid)['ingredients']
    matches = matching.match_ingredients(rows)
    assert matches[0]['product_id']==1
    shopping.generate([(rid,3)])
    assert not shopping.list_items()
    options = conversions.display_options(rows,matches)[0]
    assert options['ml']['quantity']==pytest.approx(300/1.03)
    assert options['au_cup']['quantity']==pytest.approx(300/257.5)
    assert 'item' not in options
    assert inventory.consume_stock(bid,103,'g')==pytest.approx(1800)


def test_two_bottles_and_no_oat(db):
    oat = inventory.add_stock(3,1000,'ml')
    lite = inventory.add_stock(1,1900,'ml')
    skim = inventory.add_stock(2,200,'ml')
    row = dict(product_id=2,quantity=300,unit='ml')
    result = assessment.assess([row])[0]
    assert [(a['batch_id'],a['quantity']) for a in result['allocations']]==[(skim,200),(lite,pytest.approx(100))]
    assert 'Confirm use of Lite milk' in result['issues']
    assert len(assessment.assess([dict(row,allow_split=False)])[0]['allocations'])==1
    cooking.execute(porridge(),result['allocations'],[],str(uuid4()))
    with db() as s:
        assert [s.get(Batch,b).quantity for b in (oat,skim,lite)]==pytest.approx([1000,0,1800])


def test_item_case_and_density_override(db):
    with db.begin() as s:
        s.get(Product,1).density_g_ml=1.05
        s.add(Product(id=4,name='Egg',unit_mass_g=55,preferred_unit='item'))
    assert inventory.consume_stock(inventory.add_stock(1,100,'ml'),42,'G')==pytest.approx(60)
    bid=inventory.add_stock(4,6,'item')
    assert inventory.consume_stock(bid,1,'Item')==5
    assert inventory.consume_stock(bid,55,'g')==4


def test_five_days(db):
    days=planner.window(date(2026,12,30))
    rid=porridge()
    form=dict(action='save',day=str(days[0]),slot='Breakfast',food=f'recipe-{rid}',amount='1',repeat='5')
    with db.begin() as s:
        planner.update(s,days,form)
        planner.update(s,days,dict(form,slot='Snack',food='product-1',amount='100',unit='g',repeat='1'))
    with db() as s:
        plans,extras=planner.demand(s,days)
        assert len(plans)==5 and len(extras)==1
    shopping.generate(plans,extras)
    line,=shopping.list_items()
    assert line.quantity==1600
    with db.begin() as s:
        assert not s.scalar(select(Batch))
        planner.update(s,days,dict(form,id='1',amount='.5',repeat='1'))
        planner.update(s,days,dict(action='remove',id='2'))
        assert sum(n for _,n in planner.demand(s,days)[0])==3.5
        with pytest.raises(ValueError):
            planner.update(s,days,dict(form,day=str(days[1])))
