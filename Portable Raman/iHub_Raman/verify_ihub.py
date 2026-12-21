"""Query station status over the local broker without starting a task."""
import argparse
import json
import queue
from intersect_sdk import (IntersectClient, IntersectClientCallback, IntersectClientConfig,
                           IntersectDirectMessageParams)
from raman.ihub import HIERARCHY, broker


def request(method):
    if method != "get_status":
        raise ValueError("This tool reads station status only.")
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
    opts.parse_args()
    print(json.dumps(request("get_status"),ensure_ascii=False))
