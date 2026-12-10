"""Build refund.updated events for full refunds of successful captures."""
from utils.generate_random_ids import generate_event_id, generate_uuid
from utils.generate_time import utc_now


REASONS = {
    'PENDING': ('REQUEST_RECEIVED', 'Refund request received.'),
    'PENDING_FUNDS': ('INSUFFICIENT_FUNDS', 'Waiting for refundable balance.'),
    'SUCCEEDED': ('REFUND_COMPLETED', 'The processor completed the refund.'),
    'FAILED': ('REFUND_FAILED', 'The processor could not complete the refund.'),
}
TRANSITIONS = {
    'PENDING': ('PENDING_FUNDS', 'SUCCEEDED', 'FAILED'),
    'PENDING_FUNDS': ('SUCCEEDED', 'FAILED'),
}
CAPTURE_FIELDS = ('merchant_id', 'order_reference', 'payment_id', 'processor', 'currency')


def _event(data, status, version, stamp):
    code, message = REASONS[status]
    return dict(schema_version=1, event_id=generate_event_id(), event_type='refund.updated',
                event_time=stamp, refund_version=version, update_source='Backend',
                data=dict(data, status=status, status_reason_code=code, status_reason_message=message,
                          status_updated_at=stamp,
                          refund_reference=f'refund_ref_{generate_uuid()}' if status == 'SUCCEEDED' else None))


def refund_request(capture):
    if capture.get('event_type') not in ('capture_result', 'capture.response') or capture.get('status') != 'succeeded':
        raise ValueError('A refund requires a successful capture.')
    amount = capture.get('captured_amount_minor')
    if type(amount) is not int or amount <= 0 or any(capture.get(k) in ('', None) for k in CAPTURE_FIELDS):
        raise ValueError('The capture is missing a positive captured amount or required payment details.')
    stamp = utc_now()
    data = {key: capture[key] for key in CAPTURE_FIELDS}
    data.update(refund_id=f'ref_{generate_uuid()}', processor_refund_id=f'pref_{generate_uuid()}',
                refund_amount_minor=amount, refund_reason='CUSTOMER_REQUEST', requested_at=stamp)
    return _event(data, 'PENDING', 1, stamp)


def refund_update(previous, status):
    data = previous['data']
    if status not in TRANSITIONS.get(data['status'], ()):
        raise ValueError(f"Cannot change refund status from {data['status']} to {status}.")
    return _event(data, status, previous['refund_version'] + 1, utc_now())
