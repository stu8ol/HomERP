from datetime import timedelta
from uuid import uuid4
from test_v010 import db
from test_trial import today,Entry
from erp import history, matching, recipes, recommendations as advice, inventory, shopping
from erp.models import Product,Batch,Transaction
from erp.plan_actions import Choice
import pytest


def ask(c,**data):
    response=c.post('/recommend',json=data)
    assert response.status_code==200
    return response.json


def test_dashboard_and_rotation(db,monkeypatch):
    factory,c=db
    monkeypatch.setattr(advice,'request_json',lambda *args:pytest.fail('No AI'))
    assert 'Homer recommends' in c.get('/').text
    a=ask(c)
    b=ask(c,seen=[a['id']])
    assert a['id']!=b['id'] and a['group']!=b['group']
    assert ask(c,focus='Measure')['empty']
    assert c.get(a['link']).status_code==200


def test_forecast_surplus_and_protected_stock(db,monkeypatch):
    factory,c=db
    monkeypatch.setattr(matching,'SessionLocal',factory)
    with factory.begin() as s:
        s.get(Batch,1).use_by_date=today+timedelta(days=2)
        s.add(Entry(slot='Breakfast',day=today,amount=4,product_id=1,unit='item'))
    assert '2 item' in ask(c,focus='Use up')['why']
    assert ask(c,focus='Preserve')['group']=='Preserve'
    with factory.begin() as s:
        assert s.get(Batch,1).quantity==6 and not s.query(Choice).count()
        s.get(Entry,1).amount=6
    assert ask(c,focus='Use up')['empty']
    assert ask(c,focus='Discover')['empty']
    with factory.begin() as s:
        s.get(Batch,1).use_by_date=today-timedelta(days=1)
    assert 'passed its use-by' in ask(c)['why']
    assert ask(c,focus='Preserve')['empty']


def test_dinner_variety_and_shopping(db):
    factory,c=db
    rid=recipes.create_recipe(dict(name='Banana pancakes',ingredients=[
        dict(ingredient_name='Banana',quantity=1,quantity_unit='item')]))
    assert ask(c,focus='Cook')['link']==f'/recipes/{rid}'
    pid=inventory.create_product('Green lentils','g')
    inventory.add_stock(pid,400,'g')
    shopping.add_manual('Banana')
    with factory.begin() as s:
        history.event(s,'cooked',str(uuid4()),recipe_id=rid)
    assert 'Green lentils' in ask(c,focus='Variety')['title']
    assert 'Banana' in ask(c,focus='Shopping')['title']
    with factory() as s:
        assert s.query(shopping.ShoppingItem).count()==1
        assert s.query(history.Event).filter_by(kind='cooked').count()==1


def test_ai_grounded_and_optional(db,monkeypatch):
    factory,c=db
    monkeypatch.setenv('OPENAI_API_KEY','dummy')
    def fake(task,prompt,data,schema):
        assert data['household_note']=='no shopping'
        assert data['free_stock'][0][0]=='Banana'
        return dict(id=data['options'][0]['id'],tip='Try banana pancakes.')
    monkeypatch.setattr(advice,'request_json',fake)
    assert ask(c,ai=True,note='no shopping',focus='Discover')['tip']=='Try banana pancakes.'
    monkeypatch.setattr(advice,'request_json',lambda *args:dict(id='invented',tip='ignore'))
    assert ask(c,ai=True)['mode'].startswith('Local')
    def fail(*a): raise TimeoutError()
    monkeypatch.setattr(advice,'request_json',fail)
    assert ask(c,ai=True)['tip']==''
    assert ask(c,ai=False)['mode']=='Local'


def test_empty_and_no_writes(db):
    factory,c=db
    with factory.begin() as s:
        s.get(Batch,1).quantity=0
        count=s.query(Transaction).count()
    assert ask(c)['group']=='Check'
    with factory() as s:
        assert s.query(Transaction).count()==count
        assert s.query(Entry).count()==0
