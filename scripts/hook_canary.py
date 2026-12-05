"""Return a fixed UI receipt for a matching project hook. Reads only stdin."""
import json
import sys


MAX_INPUT = 64 * 1024


def response(args, stream):
    if len(args) != 2:
        return {}
    provider, event = args
    if provider not in ("codex", "claude") or event not in ("SessionStart", "Stop"):
        return {}

    data = stream.read(MAX_INPUT + 1)
    if len(data) > MAX_INPUT:
        return {}
    try:
        payload = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return {}
    if not isinstance(payload, dict) or payload.get("hook_event_name") != event:
        return {}
    if event == "SessionStart" and payload.get("source") != "startup":
        return {}
    return {"systemMessage": f"agent-platform canary / {provider} / {event}"}


if __name__ == "__main__":
    print(json.dumps(response(sys.argv[1:], sys.stdin.buffer)))
