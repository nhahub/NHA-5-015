"""Build the historical payment journeys using the GUI workbook and event schemas."""
import json
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from Transaction_TestCases.TestCasesFromExcelReader import TestCasesFromExcelReader
from Transactions_tests.generate_order_fulfillment import generate_order_fulfillment_payload
from Transactions_tests.generate_refund import refund_request, refund_update
from utils import generate_random_ids as ids
from utils.Sql_interface import create_sql_connection


GUI_ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 8, 1, tzinfo=timezone.utc)
END = datetime(2026, 12, 1, tzinfo=timezone.utc)
NORMAL = 'PL-0001'
EXCEPTIONS = ('PL-0041', 'PL-0042', 'PL-0043', 'PL-0044', 'PL-0005', 'PL-0007',
              'PL-0329', 'PL-0330', 'PL-0345', 'PL-0349', 'PL-0352', 'PL-0353',
              'PL-0354', 'PL-0359', 'PL-0362')
MERCHANTS = (1, 2, 3, 4, 5)


def load_profiles():
    profiles = {}
    cursor = create_sql_connection()
    with closing(cursor.connection), closing(cursor):
        for merchant in MERCHANTS:
            cursor.execute('SELECT DISTINCT pm.payment_token FROM customers c '
                           'JOIN customer_payment_methods pm ON pm.customer_id = c.customer_id '
                           'WHERE c.merchant_id = ? AND pm.is_active = 1 AND pm.payment_token IS NOT NULL '
                           'ORDER BY pm.payment_token', merchant)
            tokens = [row[0] for row in cursor.fetchall() if row[0]]
            cursor.execute('SELECT terminal_id FROM terminal_machines WHERE merchant_id = ? ORDER BY terminal_id', merchant)
            terminals = [row[0] for row in cursor.fetchall() if row[0]]
            cursor.execute("SELECT DISTINCT processor FROM merchant_processor_accounts WHERE merchant_id = ? "
                           "AND settlement_currency = 'EGP' ORDER BY processor", merchant)
            processors = [row[0] for row in cursor.fetchall() if row[0]]
            if not tokens or not processors or not terminals:
                raise ValueError(f'Merchant {merchant} needs active payment tokens, terminals and an EGP processor account')
            # Payout generation groups one processor account per merchant and report date.
            profiles[merchant] = (tokens, terminals, processors[0])
    return profiles


def load_cases():
    cases = defaultdict(list)
    for row in TestCasesFromExcelReader(GUI_ROOT / 'Transactions_TestCases.xlsx').read_test_steps():
        case = row['Case ID']
        if case in (NORMAL, *EXCEPTIONS) and row['Event / action'] != 'CLOCK':
            cases[case].append((row['Dispatch T+ seconds'], row['Step'], row['Logical event T+ seconds'],
                                json.loads(row['Payload JSON'])))
    missing = set((NORMAL, *EXCEPTIONS)).difference(cases)
    if missing:
        raise ValueError(f'Missing workbook scenarios: {sorted(missing)}')
    return {case: sorted(steps, key=lambda step: step[:2]) for case, steps in cases.items()}


def stamp(value):
    return value.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def rebase_times(template, origin, start, scale):
    result = {}
    for key, value in template.items():
        if isinstance(value, dict):
            value = rebase_times(value, origin, start, scale)
        elif origin and isinstance(value, str) and (key.endswith('_at') or key.endswith('_time')):
            value = stamp(start + (datetime.fromisoformat(value.replace('Z', '+00:00')) - origin) * scale)
        result[key] = value
    return result


def payment(case, steps, start, profiles, rng):
    merchant = rng.choices(MERCHANTS, weights=(6, 1, 1, 1, 1))[0]
    tokens, terminals, processor = profiles[merchant]
    online = rng.random() < 0.75
    amount = rng.randint(100_000, 1_100_000)
    shared = dict(payment_id=ids.generate_payment_id(), order_reference=ids.generate_order_reference(),
                  attempt_id=ids.generate_attempt_id(), capture_id=ids.generate_capture_id(),
                  merchant_id=merchant, processor=processor)
    reference = ids.generate_processor_reference()
    shared.update(authorization_reference=reference, processor_reference=reference,
                  processor_capture_reference=ids.generate_processor_reference())
    scale = min(1, rng.randint(15, 30) / max(1, max(step[2] for step in steps)))
    original = steps[0][3]['event_time']
    origin = datetime.fromisoformat(original.replace('Z', '+00:00')) if original else None
    events = []
    for _, _, offset, template in steps:
        event = rebase_times(template, origin, start, scale)
        when = start + timedelta(seconds=offset * scale)
        event.update((key, value) for key, value in shared.items() if key in event)
        event.update(event_time=stamp(when), event_id=ids.generate_event_id())
        kind = event['event_type']
        for key in ('requested_amount_minor', 'authorized_amount_minor', 'expected_amount_minor', 'captured_amount_minor'):
            if event.get(key) is not None and event[key] > 0:
                event[key] = amount + int(case == 'PL-0329' and key == 'captured_amount_minor')
        if kind == 'authorization_requested':
            event.update(channel=rng.choice(('web', 'mobile')) if online else 'pos',
                         terminal_id=None if online else rng.choice(terminals),
                         ip_address=f'192.0.2.{rng.randint(1, 254)}' if online else None,
                         idempotency_key=ids.generate_idempotency_key())
            method = event['payment_method']
            method.update(type='card', card_presence='CNP' if online else 'CP',
                          entry_mode='online' if online else 'offline')
            if case == 'PL-0352':
                method.pop('token', None)
            else:
                method['token'] = rng.choice(tokens)
        if kind == 'authorization_result':
            if case == 'PL-0359':
                event['merchant_id'] = rng.choice([other for other in MERCHANTS if other != merchant])
            if event['status'] == 'authorized':
                event['authorization_code'] = ids.generate_aurhorization_code()
        if kind in ('authorization_result', 'capture_result') and not event.get('processor_event_time'):
            event['processor_event_time'] = event['event_time']
        if case == NORMAL and kind == 'capture_expected':
            event['expected_capture_at'] = stamp(start + timedelta(seconds=steps[-1][2] * scale))
            event['follow_up_at'] = stamp(start + timedelta(seconds=180))
        events.append(event)
    if case == NORMAL:
        delivered = start + timedelta(seconds=steps[-1][2] * scale + 1)
        events.append(json.loads(generate_order_fulfillment_payload(
            dict(event_type='order_fulfillment_updated', source='merchant_update', fulfillment_version=2,
                 fulfillment_status='delivered', event_time=stamp(delivered), fulfillment_occurred_at=stamp(delivered)),
            events[-1])))
    return events


def refund_events(capture, status, start):
    request = refund_request(capture)
    request['event_time'] = stamp(start)
    request['data'].update(requested_at=stamp(start), status_updated_at=stamp(start))
    response = refund_update(request, status)
    response['event_time'] = stamp(start + timedelta(seconds=3))
    response['data']['status_updated_at'] = response['event_time']
    return request, response


def build_plan(profiles, rng):
    cases = load_cases()
    days = (END - START).days
    special_slots = rng.sample(range(days * 6), len(EXCEPTIONS) + 30)
    exceptions = dict(zip(special_slots, EXCEPTIONS))
    paired_slots = iter(special_slots[len(EXCEPTIONS):])
    refund_sources = {}
    for status in ['SUCCEEDED'] * 13 + ['FAILED', 'PENDING_FUNDS']:
        sale_slot, refund_slot = sorted((next(paired_slots), next(paired_slots)))
        refund_sources[sale_slot] = (refund_slot, status)
    refunds = {}
    for day in range(days):
        # All six slots stay on the same calendar day in both UTC and Cairo.
        first = START + timedelta(days=day, minutes=rng.randrange(30, 10 * 60))
        for slot in range(6):
            number = day * 6 + slot
            start = first + timedelta(hours=2 * slot, seconds=rng.randint(-1200, 1200))
            if number in refunds:
                capture, status = refunds.pop(number)
                for event in refund_events(capture, status, start):
                    yield number, 'refund', event, capture['processor_capture_reference']
                continue
            case = exceptions.get(number, NORMAL)
            events = payment(case, cases[case], start, profiles, rng)
            for event in events:
                yield number, case, event, ''
            if number in refund_sources:
                refund_slot, status = refund_sources[number]
                refunds[refund_slot] = events[-2], status
