"""Check the registered Raman service without sending a Campaign command."""
import argparse
import json
from raman.hub_health import check_capabilities, local_session


def check_registration():
    with local_session() as hub:
        broker = hub.broker()
        rows = hub.capabilities()
    elapsed, issue = check_capabilities(rows)
    if broker != "connected" or issue:
        raise RuntimeError(issue or "Portable Raman broker is disconnected.")
    capabilities = {name: sorted(row["endpoints_schema"]["endpoints"]) for name, row in rows.items()}
    return dict(state="ONLINE", broker=broker, age_seconds=round(elapsed),
                capabilities=capabilities, endpoints=sorted(op for ops in capabilities.values() for op in ops))


if __name__=="__main__":
    opts = argparse.ArgumentParser(description=__doc__)
    opts.add_argument("--status-only",action="store_true")
    opts.parse_args()
    print(json.dumps(check_registration(),ensure_ascii=False))
