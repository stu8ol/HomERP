"""Read-only five-day simulation. Only publish() writes the shopping snapshot."""
from collections import defaultdict
from datetime import date, timedelta
from hashlib import sha256
from itertools import combinations
from math import floor

from sqlalchemy import select
from erp import history, shopping, plan_actions as actions
from erp.models import Batch, Product
from erp.expiry import date_fields
from erp.matching import match_ingredients, normalize
from erp.milk import candidates
from erp.plan_rules import acquisition_estimate, date_checks
from erp.resolution import resolve_quantity
from erp.inventory import measurement_method_for_unit, measurement_uncertainty_fraction

EPS = 1e-8
WATER = {'water','tap water','cold water','hot water','boiling water','warm water'}


def requirements(entries, products, use_ai=False):
    recipes, raw = {}, []
    for e in entries:
        if e.recipe_id:
            if e.recipe_id not in recipes:
                recipes[e.recipe_id] = shopping.get_recipe(e.recipe_id)
            recipe = recipes[e.recipe_id]
            for i in recipe['ingredients']:
                if i['is_optional'] or normalize(i['ingredient_name']) in WATER or i['quantity'] == 0:
                    continue
                raw.append(dict(i, entry=e.id, meal=recipe['name'],
                                quantity=None if i['quantity'] is None else i['quantity'] * e.amount))
        else:
            name = products[e.product_id].name
            raw.append(dict(entry=e.id, meal=name, product_id=e.product_id,
                            ingredient_name=name, quantity=e.amount, quantity_unit=e.unit))
    for r, m in zip(raw, match_ingredients(raw, use_ai=use_ai)):
        pid = m['product_id'] if not m['needs_review'] or m['method']=='dairy' else None
        r['pool'] = tuple(m.get('eligible_ids') or [pid])
        r['product_id'] = r['pool'][0]
        r['matched'] = m['method'] not in ('explicit','exact','dairy')
        r['suggestion'] = m if m['needs_review'] and m['product_id'] and not r['product_id'] else None
        r['substitute'] = m['method']=='dairy'
    return raw


def dates_for(b):
    use, best, estimate, review = date_fields(b)
    if not (use or best or estimate):
        estimate = acquisition_estimate(b)
    opened_life = b.product.opened_shelf_life_days
    if b.is_opened and b.opened_on and opened_life is not None and 0 <= opened_life < (date.max-b.opened_on).days:
        opened = b.opened_on + timedelta(days=floor(opened_life))
        estimate = min(estimate or opened,opened)
    return use,best,estimate,review


def deadline(b):
    return min((d for d in dates_for(b)[:3] if d),default=date.max)


def describe(b):
    labels = ('use-by', 'best-before', 'estimate', 'review')
    dates = dates_for(b)
    info = [f'{label} {d:%d %b}' for label,d in zip(labels,dates) if d]
    if not any(dates[:3]):
        info.insert(0,'date unknown')
    return f'#{b.id} {b.product.name} · ' + ', '.join(info)


def allocate(raw, positions, pools, today, factors):
    # Two independent ledgers test nominal coverage and lower-bound coverage.
    left, lower, results = {}, {}, {}
    for n in sorted(range(len(raw)), key=lambda i: positions[raw[i]['entry']]):
        r = raw[n]
        day, _, slot, _ = positions[r['entry']]
        when = max(day, today)
        pid, unit, want = r['product_id'], r['quantity_unit'], r['quantity']
        missing = conservative = want or 0
        notes, takes, risks, advice = [], [], set(), []
        unresolved = False
        if not pid:
            notes.append('No confirmed match')
            if r['suggestion']:
                suggestion = r['suggestion']
                notes.append(f"Possible match · {suggestion['product_name']} · {suggestion['reason']}")
        if want is None:
            notes.append('Quantity unspecified · check manually')
        for b in pools.get(r['pool'], ()):
            if r.get('replacement') and b.product_id!=pid:
                continue
            if conservative <= EPS and missing <= EPS:
                break
            ub, bb, est, review = dates_for(b)
            avail = left.setdefault(b.id, b.quantity or 0)
            low = lower.setdefault(b.id,max(0, (b.quantity or 0)-(b.quantity_uncertainty or 0)))
            if ub and ub < when:
                if avail > EPS and missing > EPS:
                    notes.append('Excluded after use-by ' + describe(b))
                    risks.add('excluded')
                continue
            if b.quantity is None:
                unresolved = True
                notes.append('Unknown quantity ' + describe(b))
                continue
            if max(low,avail) <= EPS:
                continue
            key = (unit,b.id,r['ingredient_name'])
            if key not in factors:
                try:
                    c = resolve_quantity(1,unit,b.quantity_unit,b.product,b,r['ingredient_name'])
                    margin = measurement_uncertainty_fraction(b.product,measurement_method_for_unit(unit))
                    factors[key] = (c['quantity'], c['relative_uncertainty'] + margin, c['basis'] if c['estimated'] else None)
                except (ValueError, TypeError, KeyError):
                    factors[key] = None
            if not factors[key]:
                unresolved = True
                notes.append('Missing conversion ' + describe(b))
                continue
            factor, margin, basis = factors[key]
            low_take = min(low,conservative*factor*(1+margin))
            lower[b.id] -= low_take
            conservative = max(0,conservative-low_take/(factor*(1+margin)))
            take = min(avail,missing*factor)
            if take <= 0:
                continue
            left[b.id] -= take
            missing = max(0,missing-take/factor)
            takes.append(dict(batch_id=b.id,take=take,unit=b.quantity_unit))
            notes.append(f'{take:.4g} {b.quantity_unit} from {describe(b)}')
            if basis:
                advice.append(f'#{b.id} · {basis} · 1 {unit} ≈ {factor:.4g} {b.quantity_unit}')
            if r['matched'] or b.product_id != pid and b.product_id in r['pool']:
                advice.append(f"Matched {r['ingredient_name']} to {b.product.name}")
            date_checks(b, when, (ub, bb, est, review), risks, advice)
            if r['substitute'] or b.product_id not in r['pool']:
                risks.add('confirm dairy substitution')
        if unresolved and missing > EPS:
            risks.add('verify available quantity')
        if conservative > missing + EPS:
            risks.add('quantity uncertain')
        checks = risks - {'excluded'}
        if checks:
            notes.append('Check ' + ', '.join(sorted(checks)))
        decision = ('review' if want is None else
                    'check' if unresolved and missing > EPS else 'buy' if missing > EPS else
                    'check' if checks else 'enough')
        results[n] = dict(r,day=day,slot=slot,decision=decision,missing=missing,
                          risks=risks,takes=takes,advice=advice,detail=' • '.join(notes + advice))
    return results, left


def display_rows(rows):
    """Combine only the view. Keep independent allocations for each recipe component."""
    grouped = {}
    for row in rows:
        suggestion = row.get('suggestion') or {}
        key = (row['entry'],normalize(row['ingredient_name']),row['quantity_unit'],
               row['pool'],row['quantity'] is None,suggestion.get('product_id'),
               suggestion.get('relationship'))
        if key not in grouped:
            grouped[key] = dict(row,parts=[row])
            continue
        total = grouped[key]
        total['parts'].append(row)
        if row.get('provisional'):
            total['provisional']=True
        if row['quantity'] is not None:
            total['quantity'] += row['quantity']
        total['missing'] += row['missing']
        total['risks'] = total['risks'] | row['risks']
        total['advice'] = total['advice'] + row['advice']
        decisions = {total['decision'],row['decision']}
        total['decision'] = next(d for d in ('buy','check','review','enough') if d in decisions)
        total['detail'] = ' • '.join(dict.fromkeys(p['detail'] for p in total['parts']))
    return grouped.values()


def meal_signals(entries, rows):
    """Summarise the existing allocation once per occupied day and slot."""
    grouped = defaultdict(list)
    for r in rows:
        grouped[r['entry']].append(r)
    meals = {}
    for entry in entries:
        key = entry.day, entry.slot
        meal = meals.setdefault(key, dict(short=[], checks=[], covered=0, assumptions=[], resolved=[]))
        if not grouped[entry.id]:
            meal['checks'].append(dict(ingredient_name='No stock requirements to assess',
                                       detail='Check this recipe manually.'))
        for row in display_rows(grouped[entry.id]):
            if row['decision'] == 'enough':
                meal['covered'] += 1
                if row.get('omitted') or row.get('replacement') or any(x.get('acknowledged') for x in row['parts']):
                    meal['resolved'].append(row)
                elif row['advice'] or len(row['parts'])>1:
                    meal['assumptions'].append(row)
            elif row['decision'] == 'buy':
                meal['short'].append(row)
            else:
                meal['checks'].append(row)
    for meal in meals.values():
        meal['status'] = 'short' if meal['short'] else 'check' if meal['checks'] else 'covered'
    return meals


def simulate(s, entries, days, slots, swaps=True, use_ai=False):
    today = date.today()
    products = {p.id:p for p in s.scalars(select(Product))}
    batches = list(s.scalars(select(Batch).where((Batch.quantity>0) | Batch.quantity.is_(None))))
    raw = requirements(entries,products,use_ai)
    actions.apply_choices(raw,actions.read_choices(s,entries),products)
    pools = {}
    for ids in {r['pool'] for r in raw if r['product_id']}:
        pool = (candidates(products[ids[0]], batches) if len(ids) == 1 else
                [b for b in batches if b.product_id in ids])
        pools[ids] = sorted(pool, key=lambda b:
            (b.product_id!=ids[0], deadline(b), not b.is_opened,b.id))
    pos = {e.id:(e.day,slots.index(e.slot),e.slot,e.id) for e in entries}
    factors = {}
    results, left = allocate(raw,pos,pools,today,factors)
    soon = []
    for b in batches:
        d = deadline(b)
        qty = left.get(b.id,b.quantity)
        if d != date.max and today <= d <= days[-1] and qty and qty > EPS:
            soon.append((d,f'{qty:.4g} {b.quantity_unit} left · {describe(b)}'))
    proposals = []
    # Exchange entire occupied meal slots, keeping sides with their mains.
    grouped = defaultdict(list)
    for e in entries:
        if e.day >= today:
            grouped[e.slot,e.day].append(e)
    for (slot,a), (other,b) in combinations(sorted(grouped) if swaps else [],2):
        if slot != other or a == b:
            continue
        changed = dict(pos)
        for src,dst in ((a,b),(b,a)):
            for e in grouped[slot,src]:
                changed[e.id] = (dst,*pos[e.id][1:])
        trial,_ = allocate(raw,changed,pools,today,factors)
        gain = []
        for n,r in results.items():
            t = trial[n]
            if t['missing'] > r['missing'] + EPS or t['risks'] - r['risks']:
                break
            if r['day'] in (a,b) and r['slot']==slot:
                if r['quantity'] is None or t['missing'] > EPS or t['risks']:
                    break
                if r['day']==b and r['risks'] & {'excluded','past best-before','past estimate','review due'}:
                    gain.append(r['ingredient_name'])
        else:
            if gain:
                stamp = sha256(repr((pos,raw,slot,a,b,[(x['detail'],x['missing']) for x in trial.values()])).encode()).hexdigest()
                proposals.append(dict(slot=slot,a=a,b=b,reason=', '.join(gain),stamp=stamp,
                                      ids=[e.id for d in (a,b) for e in grouped[slot,d]]))
    batch_map={b.id:b for b in batches}
    jobs=actions.followups(s)
    actions.annotate(results.values(),batch_map,jobs)
    signals=meal_signals(entries,results.values())
    controls=actions.controls(signals,list(results.values()),batch_map,products,jobs,entries)
    return dict(signals=signals,actions=controls,jobs=jobs,
                rows=list(results.values()),soon=sorted(soon),swaps=proposals,
                products=products,pools=pools,today=today)


def timing(p, day, today):
    if not p or p.shelf_life_days is None or p.shelf_life_days < 0:
        return today,'Shelf life unknown · check label'
    uncertainty = max(0,p.shelf_life_uncertainty_days or 0)
    span = max(0,floor(p.shelf_life_days-uncertainty))
    wait = max(0,(day-today).days-span)
    return today+timedelta(days=wait), f'Estimated {p.shelf_life_days:g} d · allowing {span} d after uncertainty'


def purchase_dates(rows, products, today):
    # For overlapping later windows, choose one common trip. Buy today
    # whenever the shelf-life estimate already reaches the planned meal.
    schedule = {}
    for r in rows:
        first, advice = timing(products.get(r['product_id']),r['day'],today)
        schedule[id(r)] = first, advice
    later = [r for r in rows if r['decision'] in ('buy','review') and schedule[id(r)][0]>today]
    while later:
        end = min(r['day'] for r in later)
        group = [r for r in later if schedule[id(r)][0]<=end]
        trip = max(schedule[id(r)][0] for r in group)
        for r in group:
            schedule[id(r)] = trip,schedule[id(r)][1]
        later = [r for r in later if schedule[id(r)][0]>end]
    return schedule


def publish(s, forecast):
    Item = shopping.ShoppingItem
    today = forecast['today']
    assessment = history.begin(s,'shopping',history.uid(),calendar=True,as_of=str(today))
    schedule = purchase_dates(forecast['rows'],forecast['products'],today)
    lines = {}
    for r in forecast['rows']:
        pid, name, unit = r['product_id'], r.get('replacement') or r['ingredient_name'], r['quantity_unit']
        p = forecast['products'].get(pid)
        prediction = history.snapshot(p,forecast['pools'].get(r['pool'],[]))
        prediction['assumptions'] = r['advice']
        prediction['allocations'] = r['takes']
        obs = history.record(s,assessment,dict(name=name,product_id=pid,quantity=r['quantity'],
            unit=unit,day=str(r['day']),slot=r['slot'],entry=r['entry']),r['decision'],prediction,{})
        if r['decision']=='enough':
            continue
        check = r['decision']=='check'
        qty = r['missing'] if r['missing'] > EPS else r['quantity']
        due, advice = schedule[id(r)]
        # Each meal retains its own history observation, but compatible checks
        # share one shopper decision. A check must never absorb a real purchase.
        key = (pid or normalize(name), unit, due, qty is None, r['pool'] if check else None)
        amount = f'{qty:.4g} {unit}' if qty is not None else 'amount unspecified'
        detail = f"{r['day']:%a %d %b} {r['slot']} · {r['meal']} · {amount} · {r['detail']}"
        if key not in lines:
            lines[key] = Item(name=name,product_id=pid,unit=unit,quantity=qty,checked=False,
                source='stock_check' if check else 'recipe',history_id=obs.id,
                need_on=r['day'],buy_on=due,note=detail if check else advice+' | '+detail)
        else:
            if qty is not None:
                lines[key].quantity += qty
            lines[key].note += ' | ' + detail
        obs.result = dict(shortfall=r['missing'],line_history=lines[key].history_id)
    old = list(s.scalars(select(Item).where(Item.source.in_(['recipe','stock_check']))))
    for i in lines.values():
        match = next((x for x in old if (x.source,x.product_id,x.name,x.quantity,x.unit,x.need_on,x.note)
                      == (i.source,i.product_id,i.name,i.quantity,i.unit,i.need_on,i.note)),None)
        if match:
            old.remove(match)
            i.checked,i.buy_on,i.freeze = match.checked,match.buy_on,match.freeze
            history.event(s,'list_replaced',assessment.id,match.history_id,line=history.line(match))
            s.delete(match)
        s.add(i)
    for i in old:
        history.event(s,'list_replaced',assessment.id,i.history_id,line=history.line(i))
        s.delete(i)
    s.flush()
    for i in lines.values():
        leader = s.get(history.Item,i.history_id)
        leader.result = {**leader.result, **history.line(i)}
