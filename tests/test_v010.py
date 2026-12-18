from datetime import date,timedelta
from uuid import uuid4
import socket
import re
import pytest
from sqlalchemy import create_engine,select
from sqlalchemy.orm import sessionmaker
import app
from erp import home, inventory, cooking, shopping, recipes, web_recipe, planner
from erp.database import Base
from erp.models import Batch,Transaction,Recipe


@pytest.fixture
def db(monkeypatch):
    from datetime import datetime, timezone
    from erp import models
    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026,12,18,1,21,16,tzinfo=timezone.utc)
    monkeypatch.setattr(models, "datetime", FrozenClock)
    engine=create_engine('sqlite://')
    sessions=sessionmaker(bind=engine)
    for module in (app,home,inventory,cooking,shopping,recipes,planner):
        monkeypatch.setattr(module,'SessionLocal',sessions)
    Base.metadata.create_all(engine)
    monkeypatch.setitem(app.app.config,'TESTING',True)
    pid=inventory.create_product('Banana','item')
    inventory.add_stock(pid,6,'item')
    yield sessions,app.app.test_client()
    engine.dispose()


def rendered_stamp(client, path='/'):
    page = client.get(path)
    assert page.status_code == 200
    return re.search(rb'name="stamp" value="([^"]+)"', page.data)[1].decode()


def test_quick_repeat_and_undo(db):
    s,client=db
    stamp=rendered_stamp(client)
    data=dict(stamp=stamp,quantity=1,unit='item')
    for _ in range(2):
        client.post('/quick/1',data=data)
    with s() as db:
        assert db.get(Batch,1).quantity==5
        tid=home.latest(db,1).id
    for _ in range(2):
        client.post('/quick/undo/'+str(tid))
    with s() as db:
        assert db.get(Batch,1).quantity==6
        assert len(list(db.scalars(select(Transaction))))==3


def test_date_tasks_and_expired_block(db):
    s,c=db
    stamp=rendered_stamp(c,"/tasks")
    assert b'Banana' in c.get('/tasks?minutes=1').data
    c.post('/tasks',data=dict(batch=1,stamp=stamp,field='use_by_date',value=str(date.today()-timedelta(days=1))))
    with s() as db:
        b=db.get(Batch,1)
        assert home.group_dates([b],date.today())['Past use-by']
        stamp=home.current_stamp(db,b)
    assert b'/quick/1"' not in c.get('/').data
    c.post('/quick/1',data=dict(stamp=stamp,quantity=1,unit='item'))
    with s() as db:
        assert db.get(Batch,1).quantity==6


@pytest.mark.parametrize('field,days,key',[('best_before_date',-1,'Worth checking'),
 ('estimated_expiry_date',2,'Use soon'),('use_by_date',0,'Use soon'),('review_date',-1,'Worth checking')])
def test_expiry(field,days,key):
    today=date.today()
    b=Batch(**{field:today+timedelta(days=days)})
    from erp.models import Product
    b.product=Product(name='A')
    assert len(home.group_dates([b],today)[key])==1


def test_cook_summary_and_guarded_correction(db):
    s,c=db
    rid=recipes.create_recipe(dict(name='Snack',ingredients=[dict(ingredient_name='Banana',quantity=6,quantity_unit='item')]))
    key=str(uuid4())
    r=c.post(f'/recipes/{rid}/cook/commit',json=dict(inputs=[dict(batch_id=1,expected=6,unit='item',quantity=6)],
        outputs=[dict(name='Smoothie',unit='portion',quantity=2,storage='fridge')],token=key))
    path=r.json['summary']
    page=c.get(path).data
    assert b'Low or out now' in page and b'Smoothie' in page
    with s() as db:
        tid=home.latest(db,1).id
    for used in (4,1):
        c.post(path+'/correct/'+str(tid),data=dict(used=used))
    with s() as db:
        assert db.get(Batch,1).quantity==2
    for _ in range(2):
        c.post(path,data=dict(product=1))
    assert len(shopping.list_items())==1


def test_import_draft_only(db,monkeypatch):
    s,c=db
    page='<script type="application/ld+json">{"@graph":[{"@type":["Recipe"],"name":"Breakfast","recipeYield":"2 servings","recipeIngredient":["1½ cups oats","150ml milk","Salt to taste"],"recipeInstructions":[{"itemListElement":[{"text":"Stir"}]}]}]}</script>'
    monkeypatch.setattr(web_recipe,'download',lambda url:(page,url))
    html=c.post('/recipes/import',data=dict(url='https://example.org/food')).data
    assert b'Breakfast' in html and b'Stir' in html and b'1.5' in html
    with s() as db:
        assert not db.scalar(select(Recipe))
    assert web_recipe.extract(page,'',False)['ingredients'][0]['quantity_unit']=='cup'


@pytest.mark.parametrize('line,qty,unit',[('1 1/2 tsp salt',1.5,'au_tsp'),('2 eggs',2,'item'),
    ('1–2 onions',None,None),('120g butter',120,'g'),('1/4 tbsp oil',.25,'au_tbsp')])
def test_measures(line,qty,unit):
    i=web_recipe.ingredient(line,True)
    assert (i['quantity'],i['quantity_unit'])==(qty,unit)


def test_reject_nonpublic(monkeypatch):
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**k:[(2,1,6,'',('127.0.0.1',80))])
    with pytest.raises(ValueError):
        web_recipe.download('http://example.org')


def test_pasted_fallback(db,monkeypatch):
    _,c=db
    monkeypatch.setattr(web_recipe,'request_json',lambda *a:dict(name='Soup',recipeIngredient=['2 leeks'],recipeInstructions=['Simmer']))
    assert b'Simmer' in c.post('/recipes/import',data=dict(pasted='Soup',ai='on')).data


def test_two_fresh_requests_and_stale_stocktake(db):
    s,c=db
    task=rendered_stamp(c,'/tasks')
    for expected in (5,4):
        c.post('/quick/1',data=dict(stamp=rendered_stamp(c),quantity=1,unit='item'))
        with s() as session:
            assert session.get(Batch,1).quantity==expected
    c.post('/tasks',data=dict(batch=1,field='quantity',value=6,stamp=task))
    with s() as session:
        assert session.get(Batch,1).quantity==4


def test_replay_after_undo_and_legacy_form(db):
    s,c=db
    first=rendered_stamp(c)
    with s() as session:
        legacy=str(session.get(Batch,1).updated_at)
    data=dict(stamp=first,quantity=1,unit='item')
    c.post('/quick/1',data=data)
    with s() as session:
        tid=home.latest(session,1).id
    c.post('/quick/undo/'+str(tid))
    for stale in (first,legacy):
        c.post('/quick/1',data=dict(data,stamp=stale))
    with s() as session:
        assert session.get(Batch,1).quantity==6
    assert rendered_stamp(c)!=first


def test_weighed_item_shortcut(db,monkeypatch):
    from erp import measurements
    sessions,client=db
    monkeypatch.setattr(measurements,'SessionLocal',sessions)
    pid=inventory.create_product('Apples','g')
    bid=inventory.add_stock(pid,750,'g')
    def shortcut():
        return re.search(fr'<form data-product="{pid}".*?</form>',client.get('/').text)
    assert not shortcut()
    client.post(f'/products/{pid}/preferred-unit',data={'unit':'item'})
    assert not shortcut()
    client.post(f'/products/{pid}/measurements/unit-mass',data={'units_count':5,'total_mass_g':750})
    form=shortcut()[0]
    assert 'name="unit" value="item"' in form
    stamp=re.search('name="stamp" value="([^"]+)"',form)[1]
    for _ in range(2):
        client.post(f'/quick/{bid}',data=dict(stamp=stamp,quantity=1,unit='item'))
    with sessions() as session:
        batch=session.get(Batch,bid)
        assert (batch.quantity,batch.quantity_unit)==(600,'g')
        tid=home.latest(session,bid).id
    client.post(f'/quick/undo/{tid}')
    with sessions() as session:
        assert session.get(Batch,bid).quantity==750
    client.post(f'/products/{pid}/preferred-unit',data={'unit':'g'})
    assert not shortcut()


def test_less_than_one_item_and_changed_estimate(db):
    sessions,client=db
    pid=inventory.create_product('Apples','item')
    bid=inventory.add_stock(pid,0.15,'kg')
    with sessions.begin() as s:
        s.get(Batch,bid).product.unit_mass_g=150
    page=client.get('/').text
    form=re.search(fr'<form data-product="{pid}".*?</form>',page)[0]
    stamp=re.search('name="stamp" value="([^"]+)"',form)[1]
    with sessions.begin() as s:
        s.get(Batch,bid).product.unit_mass_g=160
    client.post(f'/quick/{bid}',data=dict(stamp=stamp,quantity=1,unit='item'))
    assert f'data-product="{pid}"' not in client.get('/').text
    with sessions() as s:
        assert s.get(Batch,bid).quantity==0.15


def test_reject_invalid_preference(db):
    sessions,client=db
    assert client.post('/products/1/preferred-unit',data={'unit':'unknown'}).status_code==400
    with sessions() as s:
        assert s.get(Batch,1).product.preferred_unit=='item'
