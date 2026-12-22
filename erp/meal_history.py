"""Completed cooking sessions, including recorded components where available."""
from datetime import timezone
from sqlalchemy import select
from erp.history import Event, Item
from erp.models import Recipe


def recent(s, limit=3, offset=0):
    events = list(s.scalars(select(Event).where(
        Event.kind == 'cooked', Event.context_id.is_not(None)
    ).order_by(Event.created_at.desc(), Event.id.desc()).offset(offset).limit(limit)))
    if not events:
        return []
    missing = {e.details.get('recipe_id') for e in events if not e.details.get('recipe_name')}
    names = dict(s.execute(select(Recipe.id,Recipe.name).where(Recipe.id.in_(missing))).all()) if missing else {}
    # Earlier versions stored the recipe source on each final assessed line.
    ids = {i for e in events for i in e.details.get('item_ids') or [] if isinstance(i,str)}
    lines = {}
    keys = list(ids)
    for start in range(0,len(keys),500):
        for key,req,result in s.execute(select(Item.id,Item.requirement,Item.result)
                                       .where(Item.id.in_(keys[start:start+500]))):
            lines[key] = req,result
    meals = []
    for e in events:
        data = e.details
        title = data.get('recipe_name') or names.get(data.get('recipe_id')) or 'Recorded meal'
        used = {a.get('batch_id') for a in data.get('inputs') or []}
        sides = []
        for i in data.get('item_ids') or []:
            if not isinstance(i,str) or i not in lines:
                continue
            req,result = lines[i]
            source = req.get('source')
            if source in ('Additional ingredient','AI addition'):
                source = req.get('name')
            if source and source != title and source not in sides and any(
                    a.get('batch_id') in used and a.get('quantity',0)>0
                    for a in result.get('allocations',[])):
                sides.append(source)
        meals.append(dict(title=title, sides=sides, token=e.context_id,
                          when=e.created_at.replace(tzinfo=timezone.utc)))
    return meals
