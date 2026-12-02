#!/usr/bin/env python3
"""Finite concurrent-client US-008 test; fixture normal/flood images are separately identified."""
import argparse
import json
from pathlib import Path
import threading
import time
from urllib.request import build_opener, ProxyHandler
from ws_lifecycle_probe import Client

def probe(host, scenario):
    report={'outcome':'fail','scenario':scenario,'health':[],'errors':[]}
    clients=[]; received=[[],[]]; stop=threading.Event()
    opener=build_opener(ProxyHandler({}))
    def health():
        start=time.monotonic()
        with opener.open(f'http://{host}/healthz',timeout=1) as r: h=json.load(r)
        report['health'].append(h)
        assert time.monotonic()-start<=1, f'Health response exceeded one second: {time.monotonic()-start:.6f}s'
        assert h['ws_clients']==h['ws_log_clients']
        assert h['log_slots_peak']<=8, f"Pool peak exceeded: {h}"
        return h
    def connect(route):
        start=time.monotonic(); c=Client(host,route); clients.append(c)
        elapsed=time.monotonic()-start
        assert c.status.startswith('HTTP/1.1 101'), f'Unexpected upgrade response: {c.status}'
        assert elapsed<=2, f'Readiness exceeded two seconds: {elapsed:.6f}s'
        return c
    def counts(total):
        deadline=time.monotonic()+1
        while True:
            h=health()
            if h['ws_log_clients']==total:return h
            assert time.monotonic()<deadline,'Count cleanup timeout'
            time.sleep(.02)
    def close(c): c.close(); clients.remove(c)
    def drain(c,index):
        try:
            while not stop.is_set():
                f=c.text_frame()
                if f.startswith('[bridge][US-008-test] '):received[index].append((time.monotonic(),f))
        except Exception as e:
            if not stop.is_set():report['errors'].append(str(e))
    try:
        initial=counts(0)
        a=connect('/ws/logs'); b=connect('/ws/logs'); counts(2)
        if scenario in ('normal','backpressure'):
            for i,c in enumerate([a,b] if scenario=='normal' else [a]):
                threading.Thread(target=drain,args=(c,i),daemon=True).start()
            stream_start=time.monotonic()
            deadline=stream_start+(35 if scenario=='normal' else 63)
            while time.monotonic()<deadline:
                health();time.sleep(.9)
                if scenario=='normal' and all(len(x)>=300 for x in received):break
            stop.set()
            assert not report['errors'],report['errors']
            report['received']=received
            if scenario=='normal':
                assert len(received[0])==300 and [x[1] for x in received[0]]==[x[1] for x in received[1]]
                assert [int(x[1].split()[1]) for x in received[0]]==list(range(300))
            else:
                assert len(received[0])>1
                assert received[0][0][0]-stream_start<=3, 'Initial fixture delay exceeded three seconds'
                assert time.monotonic()-received[0][-1][0]<=4, 'Stream starved before finite fixture ended'
                assert max(y[0]-x[0] for x,y in zip(received[0],received[0][1:]))<=1
                last=health()
                if last['log_slots_peak']<8 and last['log_send_errors']==initial['log_send_errors']:
                    report['outcome']='inconclusive'
        elif scenario=='reconnect':
            for replace_first in (True,False):
                route='/ws/logs'
                survivor=b if replace_first else a
                received[0]=[]
                watcher=threading.Thread(target=drain,args=(survivor,0),daemon=True)
                survivor.socket.settimeout(5)
                watcher.start()
                warmup=time.monotonic()+3
                while not received[0]:
                    assert not report['errors'],report['errors']
                    assert time.monotonic()<warmup,'Fixture did not start within three seconds'
                    time.sleep(.02)
                survivor.socket.settimeout(.5)
                for _ in range(10):
                    before=len(received[0])
                    if replace_first:close(a);counts(1);a=connect(route)
                    else:close(b);counts(1);b=connect(route)
                    counts(2)
                    wait=time.monotonic()+1
                    while len(received[0])==before:
                        assert time.monotonic()<wait,'Survivor stopped receiving'
                        time.sleep(.02)
                stop.set(); watcher.join(6)
                # recv timeout may end the reader; retain only unexpected errors.
                assert not watcher.is_alive(), "Survivor reader did not stop"
                survivor.socket.settimeout(5)
                stop.clear()
                assert not report['errors'],report['errors']
        else:
            connect('/ws/logs');connect('/ws/logs');counts(4)
            fifth=Client(host,'/ws/logs');clients.append(fifth)
            assert fifth.status=='HTTP/1.1 503 Service Unavailable'
            close(fifth);counts(4)
            # First traffic allows the fixture's separate two-second startup.
            for c in clients:
                c.socket.settimeout(3)
                warmup=time.monotonic()+3
                while True:
                    frame=c.text_frame()
                    assert time.monotonic()<=warmup,'Fixture startup timeout'
                    if frame.startswith('[bridge][US-008-test] '):break
                c.socket.settimeout(1)
                deadline=time.monotonic()+1
                while True:
                    frame=c.text_frame()
                    assert time.monotonic()<=deadline,'Registered client stopped receiving'
                    if frame.startswith('[bridge][US-008-test] '):break
        stop.set()
        for c in list(clients):close(c)
        last=counts(0)
        assert last['log_slots']==0,'Pool not drained'
        if report['outcome']!='inconclusive':report['outcome']='pass'
    except Exception as e:report['errors'].append(f'{type(e).__name__}: {e}')
    finally:
        report['received']=received
        report['received_counts']=[len(x) for x in received]
        stop.set()
        for c in clients:c.close()
    return report

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host',required=True)
    p.add_argument('--scenario',choices=['normal','reconnect','capacity','backpressure'],required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args(); r=probe(a.host,a.scenario)
    with a.output.open('x') as out:json.dump(r,out,indent=2)
    print(r['outcome']);raise SystemExit(0 if r['outcome']=='pass' else 1)
