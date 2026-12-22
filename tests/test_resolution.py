from datetime import timedelta
from sqlalchemy import select
import pytest
import app
from test_trial import db, days, today, Entry, build
from test_intelligent_plan import add_product, preview
from erp import recipes, matching, assessment, shopping, cooking, conversions, review
from erp.resolution import Proposal
from erp.models import Product, Batch


def setup_recipe(factory, rows, scale=.5):
    rid=recipes.create_recipe(dict(name='Lemongrass chicken',ingredients=[
        dict(ingredient_name=name,quantity=q,quantity_unit=u,preparation=prep)
        for name,q,u,prep in rows]))
    with factory.begin() as s:
        s.add(Entry(day=today,slot='Dinner',recipe_id=rid,amount=scale))
    return rid


def test_vietnamese_components_and_cooking(db,monkeypatch):
    factory,c=db
    for module in (assessment,conversions,cooking):
        monkeypatch.setattr(module,'SessionLocal',factory)
    monkeypatch.setattr(review,'review_inventory',lambda **kwargs:[])
    with factory.begin() as s:
        for name,n,u in [('Garlic paste',100,'g'),('Garlic powder',50,'g'),
                         ('Garlic cloves',10,'item'),('Limes',5,'item'),
                         ('Canola oil',300,'ml'),('Peanut oil',250,'ml'),
                         ('Rice wine vinegar',200,'ml'),('Caster sugar',150,'g'),
                         ('Fish sauce',300,'ml')]:
            add_product(s,name,n,u)
    rid=setup_recipe(factory,[
        ('Garlic',2,'item','Marinade'),('Lime juice',30,'ml','Marinade'),
        ('Fish sauce',30,'ml','Marinade'),('Vegetable oil',15,'ml','Marinade'),
        ('Garlic',2,'item','Nuoc cham'),('Lime juice',45,'ml','Nuoc cham'),
        ('Fish sauce',62.5,'ml','Nuoc cham'),('Rice vinegar',60,'ml','Nuoc cham'),
        ('White sugar',30,'ml','Nuoc cham'),('Vegetable oil',7.5,'ml','Bowl')])
    f=preview(factory)
    assert len(f['rows'])==10
    m=f['signals'][today,'Dinner']
    assert m['status']=='covered' and m['covered']==6
    assert {r['ingredient_name']:r['quantity'] for r in m['assumptions']}=={
        'Garlic':2,'Lime juice':37.5,'Fish sauce':46.25,'Vegetable oil':11.25,
        'Rice vinegar':30,'White sugar':15}
    html=c.get('/plan').text
    assert '37.5 ml total' in html and 'Marinade' in html and 'Nuoc cham' in html
    build(c)
    assert not shopping.list_items()
    shopping.generate([(rid,.5)])
    assert not shopping.list_items()
    recipe=recipes.get_recipe(rid)['ingredients']
    matches=matching.match_ingredients(recipe,use_ai=False)
    assert [m['product_name'] for m in matches][:4]==['Garlic cloves','Limes','Fish sauce','Canola oil']
    assert c.get(f'/recipes/{rid}').status_code==200
    assert c.get(f'/recipes/{rid}/cook').status_code==200
    rows=[dict(product_id=m['product_id'],quantity=i['quantity']*.5,unit=i['quantity_unit'],
               name=i['ingredient_name']) for i,m in zip(recipe,matches)]
    results=assessment.assess(rows)
    assert len(results)==10
    for cooked,planned in zip(results,f['rows']):
        assert cooked['allocations'][0]['batch_id']==planned['takes'][0]['batch_id']
        assert cooked['allocations'][0]['quantity']==pytest.approx(planned['takes'][0]['take'])
    assert sum(results[i]['allocations'][0]['quantity'] for i in (1,5))==pytest.approx(1.25)


def test_cache_reuse_negative_invalidation_and_user_priority(db,monkeypatch):
    factory,c=db
    calls=[]
    def fake(task,prompt,payload,schema):
        calls.append(payload)
        return dict(matches=[dict(index=i['index'],product_id=2 if i['ingredient_name']=='Loaf' else None,
            relationship='alias' if i['ingredient_name']=='Loaf' else 'unmatched',reason='Example')
            for i in payload['ingredients']])
    monkeypatch.setenv('OPENAI_API_KEY','test')
    monkeypatch.setenv('HOMERP_AI_MATCHING','1')
    monkeypatch.setattr(matching,'request_json',fake)
    rid=setup_recipe(factory,[('Loaf',1,'item','A'),('Loaf',1,'item','A'),('Unknown fruit',1,'item','B')])
    html=c.get('/plan').text
    assert 'Possible match · Bread' in html
    assert all(r['product_id'] is None for r in preview(factory)['rows'])
    assert c.get(f'/cook/recipe/{rid}').status_code==200
    build(c)
    assert len(calls)==1 and len(calls[0]['ingredients'])==2
    with factory() as s:
        assert len(list(s.scalars(select(Proposal))))==2
    c.post('/plan',data=dict(action='remember',ingredient='Loaf',product_id='2'))
    assert preview(factory)['rows'][0]['product_id']==2
    with factory.begin() as s:
        s.add(Product(name='Peaches'))
    c.get('/plan')
    assert len(calls)==2 and len(calls[1]['ingredients'])==1
    c.post('/plan',data=dict(action='forget',alias_id=matching.list_aliases()[0]['id']))
    assert not matching.list_aliases()


def test_directional_limits_and_juice_stock(db):
    factory,c=db
    with factory.begin() as s:
        add_product(s,'Lettuce',1,'item')
        add_product(s,'Garlic paste',100,'g')
        add_product(s,'Limes',2,'item')
        add_product(s,'Peanut oil',300,'ml')
        add_product(s,'Rice wine',500,'ml')
    matches=matching.match_ingredients(['Iceberg lettuce','Garlic','Vegetable oil','Rice vinegar'],use_ai=False)
    assert all(m['needs_review'] for m in matches)
    setup_recipe(factory,[('Lime juice',60,'ml','Dressing'),('Lime',2,'item','Wedges')])
    a,b=preview(factory)['rows']
    assert a['takes'][0]['take']==1 and b['takes'][0]['take']==1
    with factory.begin() as s:
        s.scalar(select(Batch).where(Batch.quantity==2)).use_by_date=today-timedelta(days=1)
    assert all(r['decision']=='buy' for r in preview(factory)['rows'])


def test_failed_request_not_cached(db,monkeypatch):
    factory,c=db
    monkeypatch.setenv('OPENAI_API_KEY','test')
    monkeypatch.setenv('HOMERP_AI_MATCHING','1')
    def offline(*args):
        raise TimeoutError()
    monkeypatch.setattr(matching,'request_json',offline)
    assert matching.match_ingredients(['Unrecognised'])[0]['needs_review']
    with factory() as s:
        assert not list(s.scalars(select(Proposal)))


def test_disk_cache_survives_reopen_and_quantity_change(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from erp.database import Base
    url='sqlite:///'+str(tmp_path/'household.db')
    engine=create_engine(url)
    Base.metadata.create_all(engine)
    sessions=sessionmaker(bind=engine)
    monkeypatch.setattr(matching,'SessionLocal',sessions)
    with sessions.begin() as s:
        add_product(s,'Spring onions',10,'item')
    def lookup(*args):
        return {'matches':[dict(index=0,product_id=1,relationship='alias',reason='Same name'),
                           dict(index=1,product_id=None,relationship='unmatched',reason='No match')]}
    names=['Scallions','Artichokes']
    matching.match_ingredients(names,ai_request=lookup)
    engine.dispose()
    reopened=create_engine(url)
    factory=sessionmaker(bind=reopened)
    monkeypatch.setattr(matching,'SessionLocal',factory)
    with factory.begin() as s:
        s.get(Batch,1).quantity=2
    result=matching.match_ingredients(names,ai_request=lambda *args:pytest.fail('Repeated request'))
    assert [m['method'] for m in result]==['ai','ai']
    assert [m['product_id'] for m in result]==[1,None]
    assert all(m['needs_review'] for m in result)
    reopened.dispose()


def test_bottled_juice_then_fruit_use_same_balance(db,monkeypatch):
    factory,c=db
    monkeypatch.setattr(assessment,'SessionLocal',factory)
    with factory.begin() as s:
        add_product(s,'Lime juice',15,'ml',use_by_date=days[4])
        add_product(s,'Limes',3,'item')
    setup_recipe(factory,[('Lime juice',90,'ml','Marinade'),('Lime',4,'item','Bowl')])
    juice,fruit=preview(factory)['rows']
    assert [a['take'] for a in juice['takes']]==pytest.approx([15,1])
    assert fruit['takes'][0]['take']==2
    assert not fruit['missing']
    match=matching.match_ingredients(['Lime juice'],use_ai=False)[0]
    result=assessment.assess([dict(product_id=match['product_id'],eligible_ids=match['eligible_ids'],
                                   name='Lime juice',quantity=45,unit='ml')])[0]
    assert [a['quantity'] for a in result['allocations']]==pytest.approx([15,1])
