"""Only full Markdown in native user response items proves an explicit load."""
import json


def contains_body(item, wanted):
    if not isinstance(item, dict) or item.get('type') != 'input_text':
        return False
    text = item.get('text')
    return isinstance(text, str) and wanted in text


def loaded_record(record, wanted):
    if not isinstance(record, dict) or record.get('type') != 'response_item':
        return False
    payload = record.get('payload')
    if not isinstance(payload, dict):
        return False
    if payload.get('type') != 'message' or payload.get('role') != 'user':
        return False
    if not isinstance(payload.get('content'), list) or not wanted.strip():
        return False
    return any(contains_body(item, wanted.strip()) for item in payload['content'])


def session_loaded(sessions, thread_id, wanted):
    for path in sessions.glob('**/*' + thread_id + '*.jsonl'):
        with path.open() as stream:
            for line in stream:
                try:
                    if loaded_record(json.loads(line), wanted):
                        return True
                except json.JSONDecodeError:
                    continue
    return False
