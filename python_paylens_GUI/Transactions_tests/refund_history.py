"""The refund journal is separate from the daily capture/stream history."""
import json
import random
from pathlib import Path

from BatchFilesCreation.fitch_succeeded_capture_results import CAPTURE_RESULT_TYPES, _atomic_write
from Transactions_tests.generate_refund import CAPTURE_FIELDS, TRANSITIONS


def read_refunds(directory):
    path = Path(directory) / 'refund_history.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else []


def save_refunds(directory, records):
    path = Path(directory) / 'refund_history.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, lambda file: json.dump(records, file, indent=2, ensure_ascii=False))


def available_actions(records):
    if not records:
        return ('REQUEST',)
    last = records[-1]
    payload = last['payload']
    if last['outcome'] != 'accepted':
        retry_action = 'REQUEST' if payload['refund_version'] == 1 else payload['data']['status']
        return (retry_action,)
    status = payload['data']['status']
    if status == 'PENDING_FUNDS':
        return ('REQUEST', *TRANSITIONS[status])
    return TRANSITIONS.get(status, ('REQUEST',))


def choose_capture(directory, refunds):
    # Keep a full capture reserved until its refund fails.
    reserved = {tuple(r['capture_key']): r['payload']['data']['status'] for r in refunds
                if r['outcome'] == 'accepted'}
    candidates = {}
    for path in sorted(Path(directory).glob('event_history_*.json')):
        for record in json.loads(path.read_text(encoding='utf-8')):
            data = record.get('payload') or {}
            if (record.get('outcome') != 'accepted' or data.get('event_type') not in CAPTURE_RESULT_TYPES
                    or data.get('status') != 'succeeded' or type(data.get('captured_amount_minor')) is not int
                    or data['captured_amount_minor'] <= 0 or any(data.get(k) in ('', None) for k in CAPTURE_FIELDS)):
                continue
            reference = (data.get('processor_capture_reference') or data.get('capture_reference')
                         or data.get('capture_id') or data.get('event_id'))
            key = (data['merchant_id'], data['processor'], data['payment_id'], reference)
            if reference and reserved.get(key) in (None, 'FAILED'):
                candidates[key] = data
    if not candidates:
        raise ValueError('No successful capture is available to refund in the selected history directory.')
    key = random.choice(list(candidates))
    return key, candidates[key]
