from datetime import timedelta
import pytest
from sqlalchemy import select
from test_trial import db, days, today, Entry, build
from erp import history, recipes, shopping
from erp.models import Batch, Product


def split(factory):
    with factory.begin() as s:
        s.add_all([Product(id=3,name='Brown sugar',density_g_ml=.75),
                   Product(id=4,name='Carrots'), Product(id=5,name='Fish sauce')])
        s.flush()
        s.add_all([Batch(id=147,product_id=3,quantity=250,quantity_unit='g',review_date=today),
                   Batch(id=95,product_id=4,quantity=5,quantity_unit='item',
                         best_before_date=today-timedelta(days=17))])
    rid=recipes.create_recipe(dict(name='Vietnamese Noodles with Lemongrass Chicken',
        ingredients=[dict(ingredient_name=name,quantity=n,quantity_unit=unit)
        for name,n,unit in [('Brown sugar',30,'ml'),('Carrot',2,'item'),
                            ('Fish sauce',30,'ml'),('Fish sauce',62.5,'ml')]]))
    with factory.begin() as s:
        s.add_all([Entry(day=d,slot='Dinner',recipe_id=rid,amount=.5) for d in days[:2]])


def test_two_half_dinners(db):
    factory,c=db
    split(factory)
    for _ in range(2):
        html=build(c)
        lines=shopping.list_items()
        assert [(i.name,i.quantity,i.source) for i in lines]==[
            ('Brown sugar',30,'stock_check'),('Carrot',2,'stock_check'),('Fish sauce',92.5,'recipe')]
        assert html.count('data-check="yes"')==2
        assert 'Shop now · 1 items' in html or 'Shop now · 1 item' in html
        for i in lines:
            assert all(d.strftime('%a %d %b') in i.note for d in days[:2])
            assert i.need_on==today
        with factory() as s:
            assert s.get(Batch,147).quantity==250
            assert s.get(Batch,95).quantity==5
            leader=s.get(history.Item,lines[0].history_id)
            rows=list(s.scalars(select(history.Item).where(history.Item.assessment_id==leader.assessment_id,
                                                         history.Item.product_id==3)))
            assert len(rows)==2
            assert sum(r.prediction['allocations'][0]['take'] for r in rows)==pytest.approx(22.5)
    c.post('/shopping',data=dict(action='enough',item_id=lines[0].id))
    c.post('/shopping',data=dict(action='promote',item_id=lines[1].id,quantity='3'))
    assert [(i.name,i.quantity) for i in shopping.list_items()]==[('Carrot',3),('Fish sauce',92.5)]


def test_check_and_real_shortage_stay_separate(db):
    factory,c=db
    split(factory)
    with factory.begin() as s:
        s.get(Batch,95).quantity=1
    build(c)
    assert sorted((i.source,i.quantity) for i in shopping.list_items() if i.product_id==4)==[
        ('recipe',1),('stock_check',1)]
