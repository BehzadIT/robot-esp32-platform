#!/usr/bin/env python3
"""Receive-only gateway lifecycle probe; no Pico, controller or drive commands.

Uses HTTP GET/Upgrade and closes TCP connections. A pass establishes gateway
readiness/lifecycle only, never live Pico forwarding or motor qualification.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import time
from urllib.request import build_opener, ProxyHandler


class Client:
    def __init__(self, host, route="/ws/logs"):
        self.socket = socket.create_connection((host, 80), timeout=5)
        self.buffer = b''
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            self.socket.sendall((f'GET {route} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n'
                                 f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n'
                                 'Sec-WebSocket-Version: 13\r\n\r\n').encode())
            while b'\r\n\r\n' not in self.buffer:
                self.buffer += self.read_socket()
                if len(self.buffer) > 16384:
                    raise RuntimeError('Oversized upgrade response')
            header, self.buffer = self.buffer.split(b'\r\n\r\n', 1)
            self.status = header.split(b'\r\n')[0].decode()
            self.ready = []
            if self.status == 'HTTP/1.1 503 Service Unavailable':
                return
            if self.status != 'HTTP/1.1 101 Switching Protocols':
                raise RuntimeError(self.status)
            headers = dict(line.split(b':', 1) for line in header.split(b'\r\n')[1:])
            headers = {k.lower(): v.strip() for k, v in headers.items()}
            expected = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest())
            if headers.get(b'sec-websocket-accept') != expected:
                raise RuntimeError('Invalid WebSocket accept key')
            self.ready = [self.text_frame(), self.text_frame()]
            if 'ready' not in self.ready[0].lower():
                raise RuntimeError('Missing readiness text')
            ready = json.loads(self.ready[1])
            if ready.get('state') != 'ready' or ready.get('ws_path') != '/ws/logs':
                raise RuntimeError('Invalid readiness status')
        except BaseException:
            self.close()
            raise

    def read_socket(self):
        data = self.socket.recv(4096)
        if not data:
            raise RuntimeError('Connection closed before expected response')
        return data

    def read(self, length):
        while len(self.buffer) < length:
            self.buffer += self.read_socket()
        result, self.buffer = self.buffer[:length], self.buffer[length:]
        return result

    def text_frame(self):
        first, second = self.read(2)
        if first != 0x81 or second & 0x80:
            raise RuntimeError('Expected unfragmented, unmasked server text')
        length = second & 127
        if length == 126:
            length = int.from_bytes(self.read(2), 'big')
        elif length == 127:
            length = int.from_bytes(self.read(8), 'big')
        if length > 16384:
            raise RuntimeError('Oversized readiness frame')
        return self.read(length).decode()

    def close(self):
        # Unblock another thread's recv before closing the descriptor. close()
        # alone may leave that receive holding the connection until timeout.
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.socket.close()


def probe(host):
    report = {'host': host, 'checks': [], 'readiness': [], 'outcome': 'fail',
              'scope': 'Gateway lifecycle only; no application/control frames sent.'}
    active = []
    opener = build_opener(ProxyHandler({}))
    def health():
        with opener.open(f'http://{host}/healthz', timeout=5) as response:
            return json.load(response)
    def count(expected):
        deadline = time.monotonic() + 4
        while True:
            observed = health()
            if observed['uptime_ms'] < report['initial_health']['uptime_ms']:
                raise RuntimeError('Gateway rebooted during probe')
            if observed['ws_clients'] == expected:
                report['checks'].append({'expected_clients': expected, 'health': observed})
                return
            if time.monotonic() >= deadline:
                raise RuntimeError(f'Expected {expected} clients, got {observed["ws_clients"]}')
            time.sleep(.1)
    def connect():
        client = Client(host); active.append(client)
        if client.status != 'HTTP/1.1 101 Switching Protocols':
            raise RuntimeError('Unexpected admission rejection')
        report['readiness'].append(client.ready)
        return client
    try:
        report['initial_health'] = health()
        if report['initial_health']['ws_clients'] != 0:
            raise RuntimeError('Probe requires no existing clients')
        a, b = connect(), connect(); count(2)
        a.close(); active.remove(a); count(1)
        a = connect(); count(2)
        b.close(); active.remove(b); count(1)
        a.close(); active.remove(a); count(0)
        for _ in range(10):
            a = connect(); count(1)
            a.close(); active.remove(a); count(0)
        for _ in range(4):
            connect()
        count(4)
        rejected = Client(host); active.append(rejected)
        if rejected.status != 'HTTP/1.1 503 Service Unavailable':
            raise RuntimeError('Fifth client was not rejected before upgrade')
        rejected.close(); active.remove(rejected); count(4)
        for client in active:
            client.close()
        active.clear(); count(0)
        report['final_health'] = health(); report['outcome'] = 'pass'
    except Exception as exc:
        report['error'] = str(exc)
    finally:
        for client in active:
            client.close()
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True, help='Gateway IP or hostname, port 80')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = probe(args.host)
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({'outcome': result['outcome'], 'checks': len(result['checks']),
                      'error': result.get('error'), 'output': str(args.output)}))
    raise SystemExit(0 if result['outcome'] == 'pass' else 1)
