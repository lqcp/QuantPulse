#!/usr/bin/python3
"""Offline example only. Never install this synthetic signal as a trading strategy."""
import json
import os
import socket
from pathlib import Path

assert "CREDENTIALS_DIRECTORY" not in os.environ
channel = socket.socket(fileno=0)
metadata = json.loads(Path("manifest.json").read_text())
groups = json.loads(Path("universe.json").read_text())["groups"]
names = sorted(sym for group in groups.values() for sym in group)
while True:
    data = channel.recv(8192)
    if not data:
        break
    req = json.loads(data)
    res = {k: req[k] for k in ("id", "abi", "engine", "slot", "venue")}
    res.update(version=metadata["version"], ok=True)
    if req["op"] == "hello":
        result = names
    elif req["op"] == "active":
        result = True
    elif req["op"] == "configure":
        result = True
    elif req["op"] == "day":
        result = {}
    else:
        result = dict(symbol="ZHIPUUSDT", market="HK", side=-1)
    res["result"] = result
    channel.send(json.dumps(res).encode())
