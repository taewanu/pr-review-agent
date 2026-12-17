"""Local process/event fixture; never invokes GitHub or a model CLI."""

import json
import os
import signal
import sys
import time

event_path = os.environ["PRA_UI_EVENTS"]
event = {"version": 1, "time": 1, "review": "한글/repo#1", "event": "review-start"}
encoded = (json.dumps(event, ensure_ascii=False) + "\n").encode()
split = encoded.index("한".encode()) + 1
with open(event_path, "ab", buffering=0) as feed:
    feed.write(encoded[:split])
    feed.write(encoded[split:])
print(f"feed={event_path}", flush=True)
print("argument=" + (sys.argv[2] if len(sys.argv) > 2 else ""), flush=True)
if sys.argv[1] == "stop":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    print("ready", flush=True)
    while True:
        time.sleep(1)
sys.exit(7)
