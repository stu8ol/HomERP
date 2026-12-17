"""Only plain dairy variants may be offered together."""
import re

def kind(name):
    words = re.findall(r'[a-z0-9]+', (name or '').lower())
    if 'milk' not in words:
        return None
    words.remove('milk')
    return {'': 'plain', 'skim': 'skim', 'skimmed': 'skim',
            'light': 'lite', 'lite': 'lite', 'low fat': 'lite',
            'full cream': 'whole', 'whole': 'whole'}.get(' '.join(words))


def candidates(product, batches):
    if not kind(product.name):
        return [b for b in batches if b.product_id == product.id]
    return sorted((b for b in batches if kind(b.product.name)),
                  key=lambda b: (b.product_id != product.id, not b.is_opened, b.id))
