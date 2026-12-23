"""Bounded native JSON-lines RPC; callbacks and response bodies stay untrusted."""
import asyncio
import json


MAX_LINE = 16 * 1024 * 1024
MAX_PROTOCOL = 20 * 1024 * 1024
RPC_TIMEOUT = 20


class NativeRPC:
    def __init__(self, process):
        self.process = process
        self.sequence = 0
        self.received = 0

    async def send(self, message):
        self.process.stdin.write((json.dumps(message) + '\n').encode())
        await asyncio.wait_for(self.process.stdin.drain(), timeout=RPC_TIMEOUT)

    async def read(self):
        line = await self.process.stdout.readline()
        if not line:
            raise ValueError('Native protocol ended without required evidence')
        self.received += len(line)
        if len(line) > MAX_LINE or self.received > MAX_PROTOCOL:
            raise ValueError('Native protocol exceeds output bound')
        try:
            message = json.loads(line)
        except (UnicodeError, json.JSONDecodeError) as error:
            raise ValueError('Malformed native protocol JSON') from error
        if not isinstance(message, dict):
            raise ValueError('Malformed native protocol message')
        return message

    async def rpc(self, method, params):
        self.sequence += 1
        identifier = self.sequence
        async with asyncio.timeout(RPC_TIMEOUT):
            await self.send({'id': identifier, 'method': method, 'params': params})
            while True:
                message = await self.read()
                if type(message.get('id')) is int and message['id'] == identifier:
                    if 'result' not in message or 'error' in message:
                        raise ValueError('Native RPC failed (response body suppressed)')
                    return message['result']
                # Never honor a server callback, tool request or approval.
                if 'id' in message:
                    raise ValueError('Unexpected native callback request')

    async def notification(self):
        message = await self.read()
        if 'id' in message:
            raise ValueError('Unexpected native callback during offline loading')
