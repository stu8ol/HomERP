from datetime import timedelta
import pytest
from sqlalchemy import select
from test_trial import db, today, days, Entry, build
from test_intelligent_plan import add_product,preview
from erp import recipes, home, assessment, cooking, conversions, review, shopping, plan_actions
from erp.models import Batch, Product, Transaction
from erp.plan_actions import Choice, FollowUp


@pytest.fixture
def kitchen(db,monkeypatch):
    factory,c=db
    for module in (home,assessment,cooking,conversions):
        monkeypatch.setattr(module,'SessionLocal',factory)
    monkeypatch.setattr(review,'review_inventory',lambda **kwargs:[])
    monkeypatch.setenv('HOMERP_AI_MATCHING','0')
    return db


def dinners(factory,stock=0):
    with factory.begin() as s:
        add_product(s,'Chillies',5,'item',use_by_date=days[3])
        add_product(s,'Carrots',8,'item',best_before_date=today-timedelta(days=5))
        if stock:
            add_product(s,'Rice vermicelli',stock,'g')
    rid=recipes.create_recipe(dict(name='Vietnamese chicken',ingredients=[
        dict(ingredient_name=name,quantity=q,quantity_unit=u)
        for name,q,u in [('Red bird’s eye chilli',1,'item'),('Rice vermicelli',200,'g'),
                         ('Bean sprouts',750,'ml'),('Carrot',2,'item'),('Mint',None,None)]]))
    with factory.begin() as s:
        s.add_all([Entry(day=d,slot='Dinner',recipe_id=rid,amount=.5) for d in days[:2]])
    return rid


def row(factory,name,day=0):
    return next(r for r in preview(factory)['actions'].values()
                if r['ingredient_name']==name and r['day']==days[day])


def act(kitchen,name,action,day=0,**kwargs):
    factory,c=kitchen
    r=row(factory,name,day)
    html=c.post('/plan',data=dict(action=action,token=r['token'],**kwargs),follow_redirects=True).text
    assert 'Rebuild shopping to update' in html,html[:3200]
    return html


def test_one_meal_only_and_cook(kitchen):
    factory,c=kitchen
    rid=dinners(factory)
    act(kitchen,'Red bird’s eye chilli','replace',product_id=3)
    act(kitchen,'Bean sprouts','omit')
    f=preview(factory)
    assert f['rows'][0]['takes'][0]['take']==.5
    assert f['rows'][2]['omitted']
    assert not f['rows'][5]['takes'] and not f['rows'][7].get('omitted')
    build(c)
    lines={i.name:i.quantity for i in shopping.list_items()}
    assert lines['Bean sprouts']==375 and lines['Red bird’s eye chilli']==.5
    planned=c.get(f'/recipes/{rid}/cook?entry=1').text
    assert 'Bean sprouts' not in planned and '"planned_product": true' in planned
    assert 'Bean sprouts' in c.get(f'/recipes/{rid}/cook').text
    act(kitchen,'Bean sprouts','restore')
    assert not preview(factory)['rows'][2].get('omitted')
    c.post('/plan',data=dict(action='remove',id=1))
    with factory() as s:
        assert not s.query(Choice).count()


@pytest.mark.parametrize('stock',[0,75])
def test_enough_minimum_task_and_undo(kitchen,stock):
    factory,c=kitchen
    dinners(factory,stock)
    r=row(factory,'Rice vermicelli')
    assert r['extra']==200-stock
    html=act(kitchen,'Rice vermicelli','enough')
    assert 'Undo Enough' in html
    c.post('/plan',data=dict(action='enough',token=r['token']))
    with factory() as s:
        b=s.get(Batch,3)
        assert b.quantity==200 and b.quantity_source=='plan_enough'
        assert s.query(FollowUp).count()==1
        signature=plan_actions.stamp(b)
    assert 'check the packet' in c.get('/tasks?minutes=1').text
    build(c)
    assert all(i.name!='Rice vermicelli' for i in shopping.list_items())
    c.post('/plan',data=dict(action='undo_count',batch=3,stamp=signature))
    with factory() as s:
        assert s.get(Batch,3).quantity==stock
        assert not s.query(FollowUp).count()


def test_deferred_jobs_survive_consumption_and_reset(kitchen):
    factory,c=kitchen
    dinners(factory)
    act(kitchen,'Carrot','ok')
    act(kitchen,'Mint','ok')
    act(kitchen,'Rice vermicelli','enough')
    assert row(factory,'Carrot',1)['decision']=='enough'
    assert row(factory,'Mint')['decision']=='enough'
    with factory.begin() as s:
        b=s.get(Batch,3)
        old=plan_actions.stamp(b)
        from erp.inventory import change_stock_in_session, TransactionType
        change_stock_in_session(s,3,200,'g',TransactionType.CONSUME,'cook')
    c.post('/plan',data=dict(action='undo_count',batch=3,stamp=old))
    c.post('/plan?start='+str(today),data=dict(action='reset',start=str(today)))
    html=c.get('/tasks?minutes=1').text
    assert 'check the packet' in html and 'set the next check' in html
    for bid,field,value in [(3,'quantity',120),(2,'review_date',str(days[3]))]:
        with factory() as s:
            stamp=home.current_stamp(s,s.get(Batch,bid))
        c.post('/tasks',data=dict(batch=bid,stamp=stamp,field=field,value=value))
    with factory() as s:
        assert s.get(Batch,3).quantity==120
        assert s.get(Batch,2).best_before_date==today-timedelta(days=5)
        assert not plan_actions.followups(s)
        assert not s.query(Choice).count()


def test_use_by_cannot_be_acknowledged(kitchen):
    factory,c=kitchen
    dinners(factory,75)
    with factory.begin() as s:
        s.get(Batch,2).use_by_date=today-timedelta(days=1)
    r=row(factory,'Carrot')
    assert not r['can_ok'] and not r['extra']
    for action in ('ok','enough'):
        c.post('/plan',data=dict(action=action,token=r['token']))
    with factory() as s:
        assert not s.query(Choice).count()
        assert s.get(Batch,2).quantity==8


def test_date_check_reopens_on_change(kitchen):
    factory,c=kitchen
    dinners(factory)
    act(kitchen,'Carrot','ok')
    assert row(factory,'Carrot')['decision']=='enough'
    with factory.begin() as s:
        s.get(Batch,2).best_before_date=today-timedelta(days=2)
    assert row(factory,'Carrot')['decision']=='check'
    with factory() as s:
        assert not plan_actions.followups(s)


def test_enough_does_not_swallow_expired_stock(kitchen):
    factory,c=kitchen
    dinners(factory,75)
    with factory.begin() as s:
        s.get(Batch,3).best_before_date=today-timedelta(days=1)
    act(kitchen,'Rice vermicelli','enough')
    with factory() as s:
        assert s.get(Batch,3).quantity==75
        assert s.get(Batch,4).quantity==125
    assert 'past best-before' in row(factory,'Rice vermicelli')['risks']
