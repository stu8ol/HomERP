"""Shared structured AI requests; no database writes."""
import json
import logging
import os
from logging.handlers import RotatingFileHandler
from time import perf_counter
from erp.database import PROJECT_ROOT


def _logger():
    logger = logging.getLogger('homerp.ai')
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    if not logger.handlers:
        path = PROJECT_ROOT / 'logs'
        path.mkdir(exist_ok=True)
        handler = RotatingFileHandler(path / 'homerp_ai.log', maxBytes=5*1024*1024, backupCount=5, encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s | %(levelname)s | %(message)s'))
        logger.addHandler(handler)
    return logger


def request_json(task, instructions, payload, schema, *, model=None, effort=None, client=None):
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / '.env')
    model = model or os.getenv('HOMERP_AI_MODEL', 'gpt-6-luna')
    effort = effort or os.getenv('HOMERP_AI_EFFORT', 'none')
    if client is None:
        from openai import OpenAI
        client = OpenAI(timeout=30, max_retries=1)
    logger = _logger()
    start = perf_counter()
    logger.debug('task=%s model=%s effort=%s instructions=%s payload=%s schema=%s', task, model, effort, instructions, ('[private]' if task=='homer_recommends' else json.dumps(payload)), json.dumps(schema))
    try:
        response = client.responses.create(model=model, reasoning={'effort': effort}, instructions=instructions,
            input=json.dumps(payload), text={'format': {'type':'json_schema','name':task,'strict':True,'schema':schema}},
            store=False, max_output_tokens=4000)
        usage = response.usage
        cost = None
        if usage and model == 'gpt-6-luna':
            cost = (usage.input_tokens * .10 + usage.output_tokens * .50)/1e6
        logger.info('task=%s model=%s elapsed=%.3f usage=%s estimated_uncached_usd=%s status=%s', task, model, perf_counter()-start, usage, cost, response.status)
        logger.debug('response=%s', '[private]' if task=='homer_recommends' else response.output_text)
        if response.status != 'completed':
            raise ValueError('AI response incomplete')
        return json.loads(response.output_text)
    except Exception as exc:
        logger.error('task=%s failed after %.3fs: %s', task, perf_counter()-start, type(exc).__name__)
        raise
