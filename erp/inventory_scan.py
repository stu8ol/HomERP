"""Notebook helper for HomERP. Preview first, then explicitly select new stock."""
import json
from pathlib import Path
from difflib import get_close_matches
from sqlalchemy import select
from erp.database import SessionLocal
from erp.inventory import _create_product, _add_batch
from erp.models import Product, Transaction


def inventory_scan(data="fridge_door.json", *, include=None, amounts=None, commit=False):
    """Accept a path or decoded dict. amounts maps integer IDs to (quantity, unit).
    Existing product names are skipped even when stock is zero. Similar names
    are shown for manual review. Include both IDs to add two of the same product.
    """
    if not isinstance(data, dict):
        data = json.loads(Path(data).read_text(encoding="utf-8-sig"))
    items = data["items"]
    ids = {r["id"] for r in items}
    selected = set(include) if include is not None else {
        r["id"] for r in items if r["confidence"] == "clear"}
    amounts = amounts or {}
    if len(ids) != len(items) or (selected | set(amounts)) - ids:
        raise ValueError("Duplicate or unknown row ID")
    if commit and include is None:
        raise ValueError("Pass include=[...] with the IDs you reviewed")
    def key(s):
        return "".join(c for c in s.casefold() if c.isalnum())
    result = []
    with SessionLocal.begin() as db:
        existing = {key(p.name): p.name for p in db.scalars(select(Product))}
        seen = set(db.scalars(select(Transaction.note).where(Transaction.source == "photo_scan")))
        new = {}
        for r in items:
            i, name = r["id"], r["name"].strip()
            k = key(name)
            if not k:
                raise ValueError("Missing product name")
            marker = f'[{data["scan_id"]}/{i}]'
            q, unit = amounts.get(i, (r["quantity"], r["unit"]))
            matches = get_close_matches(k, existing, n=2, cutoff=.64)
            matches += [x for x in existing if x and (x in k or k in x) and x not in matches]
            hint = ", ".join(existing[x] for x in matches)
            if any(n and n.startswith(marker) for n in seen):
                status = "already imported"
            elif k in existing:
                status = "skip existing"
            elif i not in selected:
                status = "review"
            elif not commit:
                status = "candidate"
            else:
                if k not in new:
                    new[k] = _create_product(db, name, unit, data["storage"])
                note = f'{marker} {r.get("brand") or ""} {r["shelf"]} {r.get("note") or ""}'
                if unit == "item":
                    note += " Container count only, fill unknown."
                bid = _add_batch(db, new[k], q, unit, storage_location=data["storage"],
                                 source="photo_scan", note=note, is_opened=r.get("is_opened"))
                status = f"added batch {bid}"
            result.append((i, r["shelf"], name, r.get("brand") or "", q, unit, status, hint))
    for i, shelf, name, brand, q, unit, status, hint in result:
        print(f"{i:2} {shelf} {name} {brand} | {q} {unit} | {status}" +
              (f" | compare with {hint}" if hint else ""))
    return [row[0] for row in result if row[6] == "candidate" or row[6].startswith("added batch")]
