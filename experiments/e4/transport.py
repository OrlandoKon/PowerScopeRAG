"""Keep the experiment's request payload and stage accounting."""
import json
import re
import time
import unicodedata
from contextvars import ContextVar
from dataclasses import dataclass, field

PHASE = ContextVar('e4_phase')
TRACE = ContextVar('e4_trace')
MEMO = ContextVar('e4_memo')


STANDARD = re.compile(r'(?:GB\s*[/_]?\s*T?|DL\s*[/_]?\s*T|NB\s*[/_]?\s*T|'
                      r'JB\s*[/_]?\s*T|Q\s*[/_]?\s*GDW|DB\d+(?:\s*[/_]?\s*T)?)\s*'
                      r'[0-9]+(?:\.[0-9]+)*(?:\s*[-–—－]\s*[0-9]{4})?', re.I)


def norm(value):
    return re.sub(r'[^0-9A-Za-z\u4e00-\u9fff.]+', '', unicodedata.normalize('NFKC', value)).lower()


def standard_ids(value):
    return {norm(match.group()) for match in STANDARD.finditer(unicodedata.normalize('NFKC', value))}


@dataclass
class Memo:
    enabled: bool
    responses: dict = field(default_factory=dict)
    tools: dict = field(default_factory=dict)


def tracked(client, budget):
    def call(**kwargs):
        phase = PHASE.get()
        memo = MEMO.get()
        key = json.dumps(kwargs, ensure_ascii=False, sort_keys=True)
        cached = memo.enabled and key in memo.responses
        if cached:
            response, event = memo.responses[key]
        else:
            start = time.perf_counter()
            response = budget.completion('frontier_' + phase, kwargs)
            choice = response.choices[0]
            if choice.finish_reason != 'stop' or not (choice.message.content or '').strip() or not response.usage:
                raise RuntimeError(f'Incomplete model output for {phase}')
            event = {'seconds': time.perf_counter() - start, 'usage': response.usage.model_dump()}
            if memo.enabled:
                memo.responses[key] = response, event
        TRACE.get().append(dict(event, stage=phase, shared=cached))
        return response
    client.chat.completions.create = call
