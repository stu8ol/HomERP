from datetime import date,timedelta
import re
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
import app
from erp import planner,shopping,recipes,matching,inventory,forecast,history
from erp.database import Base
from erp.models import Product,Batch

today=date.today()
days=planner.window(today)
Entry=planner.Entry
Item=shopping.ShoppingItem

@pytest.fixture
def db(monkeypatch):
    engine=create_engine('sqlite://')
    factory=sessionmaker(bind=engine)
    for module in (planner,shopping,recipes,matching,inventory,app):
        monkeypatch.setattr(module,'SessionLocal',factory)
    monkeypatch.setattr(shopping,'request_json',lambda *args:dict(items=[]))
    monkeypatch.setitem(app.app.config,'TESTING',True)
    Base.metadata.create_all(engine)
    with factory.begin() as s:
        s.add_all([Product(name='Chicken',preferred_unit='item',shelf_life_days=2.5,shelf_life_uncertainty_days=.5),
                   Product(name='Bread',preferred_unit='item')])
    yield factory, app.app.test_client()
    engine.dispose()


def meal(day,pid=1,amount=1):
    return Entry(day=days[day],product_id=pid,amount=amount,unit='item',slot='Dinner')


def stock(pid=1,qty=1,**dates):
    return Batch(product_id=pid,quantity=qty,quantity_unit='item',**dates)


def build(c):
    r=c.post('/plan',data=dict(action='shopping'))
    assert r.location=='/shopping'
    return c.get(r.location).text


def test_chronology_mixed_and_first_expiry(db):
    factory,c=db
    rid=recipes.create_recipe(dict(name='Roast',ingredients=[
        dict(ingredient_name='Chicken',quantity=1,quantity_unit='item'),
        dict(ingredient_name='Water',quantity=100,quantity_unit='ml')]))
    with factory.begin() as s:
        s.add_all([meal(4),meal(2),Entry(day=today,slot='Lunch',recipe_id=rid,amount=1),
                   stock(use_by_date=days[3]),stock(use_by_date=today)])
    assert 'Buy later' in build(c)
    i,=shopping.list_items()
    assert (i.quantity,i.need_on,i.buy_on)==(1,days[4],days[2])
    with factory() as s:
        assert [b.quantity for b in s.scalars(select(Batch))]==[1,1]
        rows=sorted(s.scalars(select(history.Item)),key=lambda x:x.requirement['day'])
        assert [[a['batch_id'] for a in x.prediction['allocations']] for x in rows]==[[2],[1],[]]


@pytest.mark.parametrize('dates,expected,source',[
    ({'use_by_date':today},'Excluded after use-by','recipe'),
    ({'best_before_date':today},'past best-before','stock_check'),
    ({'estimated_expiry_date':today},'past estimate','stock_check'),
    ({},'unknown date','stock_check'),
    ({'review_date':today},'review due','stock_check'),
    ({'quantity_uncertainty':.3,'use_by_date':days[4]},'quantity uncertain','stock_check')])
def test_checks_and_promotion(db,dates,expected,source):
    factory,c=db
    with factory.begin() as s:
        s.add_all([meal(3),stock(**dates)])
    assert expected in build(c)
    line,=shopping.list_items()
    assert line.source==source
    if source=='stock_check':
        assert not shopping.sync_checks([dict(id=line.id,revision=line.revision,checked=True)],'test')
        c.post('/shopping',data=dict(action='promote',item_id=line.id,quantity='2'))
        promoted,=shopping.list_items()
        assert promoted.source=='manual' and promoted.quantity==2


def test_confirm_swap_and_stale(db):
    factory,c=db
    with factory.begin() as s:
        s.add_all([meal(4),meal(0,2),stock(use_by_date=days[1]),stock(2,use_by_date=days[4])])
    page=c.get('/plan').text
    assert 'Use sooner' in page
    stamp=re.search('name="stamp" value="([^"]+)"',page)[1]
    with factory() as s:
        assert s.get(Entry,1).day==days[4]
    data=dict(action='swap',stamp=stamp)
    c.post('/plan',data=data)
    c.post('/plan',data=data)
    with factory() as s:
        assert [s.get(Entry,i).day for i in (1,2)]==[today,days[4]]
    build(c)
    assert not shopping.list_items()


def test_no_swap_new_shortage(db):
    factory,c=db
    with factory.begin() as s:
        s.add_all([meal(4),meal(0,2),stock(use_by_date=days[1]),stock(2,use_by_date=today)])
    assert 'Confirm swap' not in c.get('/plan').text


def test_schedule_and_manual(db):
    factory,c=db
    shopping.add_manual('Soap')
    shopping.resolve(1,'toggle')
    with factory.begin() as s:
        s.add_all([meal(0),meal(4),meal(4,2)])
    page=build(c)
    assert 'Shelf life unknown' in page and 'Buy later' in page
    now,later=sorted([x for x in shopping.list_items() if x.product_id==1],key=lambda x:x.need_on)
    assert now.due and not later.due
    assert c.get('/shopping/shop').text.count('Collect Chicken')==1
    data=dict(action='schedule',mode='date',day=str(days[3]),revision=later.revision,item_id=later.id)
    c.post('/shopping',data=data)
    with factory() as s:
        i=s.get(Item,later.id)
        assert i.buy_on==days[3]
        data.update(revision=i.revision,mode='freeze')
    c.post('/shopping',data=data)
    build(c)
    assert '· Freeze' in c.get('/shopping/shop').text
    assert any(i.checked and i.name=='Soap' for i in shopping.list_items())
    assert any(i.freeze and i.due for i in shopping.list_items())


def test_replay_conflict_and_malformed(db):
    factory,c=db
    shopping.add_manual('Soap')
    i,=shopping.list_items()
    change=dict(id=i.id,revision=i.revision,checked=True)
    def sync(*changes):
        return c.post('/shopping/sync',json=dict(changes=changes))
    assert sync(change,dict(change,checked=1)).status_code==400
    assert not shopping.list_items()[0].checked
    result=sync(change).json
    assert result['accepted'][i.revision]!=i.revision and result==sync(change).json
    shopping.resolve(i.id,'toggle')
    assert sync(change).json==dict(accepted={})
    shopping.clear()
    shopping.add_manual('Other')
    assert sync(change).json==dict(accepted={})
    assert not shopping.list_items()[0].checked


def test_two_later_meals_one_trip(db):
    factory,c=db
    with factory.begin() as s:
        s.add_all([meal(3),meal(4)])
    build(c)
    line,=shopping.list_items()
    assert (line.quantity,line.buy_on,line.need_on)==(2,days[2],days[3])
    shopping.resolve(line.id,'toggle')
    build(c)
    assert shopping.list_items()[0].checked


def test_opened_estimate_and_dairy_pool(db):
    factory,c=db
    with factory.begin() as s:
        s.get(Product,1).opened_shelf_life_days=1
        s.add_all([meal(3),stock(is_opened=True,opened_on=today,use_by_date=days[4])])
    assert 'past estimate' in build(c)
    with factory.begin() as s:
        s.add_all([Product(name='Lite milk'),Product(name='Whole milk')])
        s.flush()
        s.add_all([stock(3,1,use_by_date=days[4]),meal(0,4),meal(2,3)])
    build(c)
    rows=[i for i in shopping.list_items() if i.product_id in (3,4)]
    assert {(x.product_id,x.source) for x in rows}=={(4,'stock_check'),(3,'recipe')}


def test_partial_batch_conversion(db):
    factory,c=db
    with factory.begin() as s:
        s.add(Batch(product_id=1,quantity=.8,quantity_unit='kg',use_by_date=days[4]))
        for day in (4,0):
            s.add(Entry(day=days[day],slot='Lunch',product_id=1,amount=500,unit='g'))
    build(c)
    line,=shopping.list_items()
    assert line.quantity==pytest.approx(200)
    assert line.need_on==days[4]


def test_slot_signals(db):
    factory,c=db
    assert 'class="signal"' not in c.get('/plan').text
    with factory.begin() as s:
        s.add_all([meal(0),meal(2),meal(2,2),meal(3,2),
                   stock(qty=3,use_by_date=days[1]),stock(2,qty=5)])
    page=c.get('/plan').text
    assert page.count('class="signal"') == 3
    for index,status in [(0,'covered'),(2,'short'),(3,'check')]:
        assert f'day marked {status}' in page
        assert f'aria-controls="stock-{days[index]}-Dinner"' in page
    panel=page.split(f'id="stock-{days[2]}-Dinner" hidden>')[1].split('</div>')[0]
    assert 'Excluded after use-by' in panel and 'unknown date' in panel
    assert panel.index('Chicken') < panel.index('Bread')
