import pytest
from test_v010 import db
from test_recommendations import ask
from erp import recommendations as advice, muse


def test_weighted_choice(monkeypatch):
    def choose(keys, weights, k):
        assert weights == [35,20,10,10,10,10,5]
        assert keys == ['Practical','Cooking & recipe discovery','Health & nutrition',
                        'Cost savings','Culinary adventure','Did you know?','Surprise me']
        return [keys[-1]]
    monkeypatch.setattr(muse.random,'choices',choose)
    assert muse.draw()==muse.OPEN


@pytest.mark.parametrize('topic',muse.MIX)
def test_any_topic(db,monkeypatch,topic):
    _,c=db
    monkeypatch.setenv('OPENAI_API_KEY','dummy')
    monkeypatch.setattr(muse,'draw',lambda:topic)
    def fake(task,prompt,data,schema):
        assert task=='homer_recommends'
        assert data['recent_ideas']==['One idea']
        assert data['household_note']=='quick'
        if topic==muse.PRACTICAL:
            assert all(o['group'] in muse.TASKS for o in data['options'])
            return dict(id=data['options'][0]['id'],tip='Check the cupboard.')
        assert 'options' not in data
        if topic==muse.FACT:
            return dict(fact='tomato')
        if topic==muse.OPEN:
            assert 'recipes' not in data and 'facts' not in data
        return dict(title='A picnic',tip='Try a banana picnic.',ingredient='Banana',recipe='')
    monkeypatch.setattr(advice,'request_json',fake)
    card=ask(c,ai=True,note='quick',recent_ideas=['One idea'])
    assert card['mode'].startswith('AI')
    if topic==muse.PRACTICAL:
        assert card['group'] in muse.TASKS
    else:
        assert card['group']==topic
        if topic==muse.FACT:
            assert card['link']==muse.FACTS['tomato'][3]
        else:
            assert 'Banana' in card['why'] and not card['link']


def test_direct_facts_and_recipe(db,monkeypatch):
    _,c=db
    monkeypatch.setenv('OPENAI_API_KEY','dummy')
    monkeypatch.setattr(muse,'draw',lambda:pytest.fail('Unexpected draw'))
    def fake(task,prompt,data,schema):
        if 'facts' in data:
            return dict(fact=next(iter(data['facts'])))
        return dict(title='Try mejadra',tip='Add crisp onions.',recipe='mejadra',ingredient='')
    monkeypatch.setattr(advice,'request_json',fake)
    seen=[]
    for _ in muse.FACTS:
        card=ask(c,focus=muse.FACT,ai=True,seen=seen)
        assert card['id'] not in seen
        seen.append(card['id'])
    assert ask(c,focus=muse.FACT,ai=True,seen=seen)['empty']
    assert ask(c,focus=muse.COOKING,ai=True)['link']=='https://www.recipetineats.com/middle-eastern-rice-mejadra/'
    assert ask(c,focus=muse.OPEN,ai=True)['mode'].startswith('Local')


def test_no_key_fallback(db,monkeypatch):
    _,c=db
    # load_dotenv restores deleted keys from .env but respects an explicit empty value.
    monkeypatch.setenv('OPENAI_API_KEY','')
    monkeypatch.setattr(advice,'request_json',lambda *args:pytest.fail('Unexpected AI call'))
    assert ask(c,focus=muse.OPEN,ai=True)['mode']=='Local · no API key'


def test_untrusted_fields(db,monkeypatch):
    _,c=db
    monkeypatch.setenv('OPENAI_API_KEY','dummy')
    for bad in [dict(ingredient='invented'),dict(recipe='https://bad'),dict(tip='https://bad')]:
        monkeypatch.setattr(advice,'request_json',lambda *args:dict(
            dict(title='Dinner',tip='A meal',recipe='',ingredient=''),**bad))
        assert ask(c,focus=muse.ADVENTURE,ai=True)['mode'].startswith('Local')
