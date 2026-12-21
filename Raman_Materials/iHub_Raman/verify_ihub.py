"""Only simulate and query state over the actual local broker."""
import argparse
import json
import queue
import tempfile
from pathlib import Path
from intersect_sdk import (IntersectClient, IntersectClientCallback, IntersectClientConfig,
                           IntersectDirectMessageParams)
from raman.controller import Controller
from raman.ihub import HIERARCHY, broker, service


def request(method):
    replies = queue.Queue()
    def receive(source, operation, error, payload):
        if source == destination and operation == "Portable_Raman."+method:
            replies.put((error,payload))
        return None
    destination = HIERARCHY.hierarchy_string(".")
    msg = IntersectDirectMessageParams(destination=destination,
            operation="Portable_Raman."+method, payload=None)
    client = IntersectClient(IntersectClientConfig(brokers=[broker()],
        initial_message_event_config=IntersectClientCallback(messages_to_send=[msg])), user_callback=receive)
    try:
        client.startup()
        error,data = replies.get(timeout=20)
        if error:
            raise RuntimeError(str(data))
        return data
    finally:
        client.shutdown()


if __name__=="__main__":
    opts = argparse.ArgumentParser(description=__doc__)
    opts.add_argument("--status-only",action="store_true")
    args = opts.parse_args()
    if args.status_only:
        print(json.dumps(request("get_status"),ensure_ascii=False))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            ctl = Controller(Path(tmp))
            svc = service(ctl)
            try:
                svc.startup()
                if not svc.is_connected():
                    raise RuntimeError("Not connected")
                demo = request("simulate")
                print("Simulate",demo,flush=True)
                ctl.thread.join(10)
                final = request("get_status")
                print("Status",final,flush=True)
                assert final["session_id"] == demo["session_id"] and final["state"] == "SIMULATED"
                assert final["point"]==4 and not final["task_id"]
            finally:
                svc.shutdown()
