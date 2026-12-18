"""
Runs one tracking check (GitHub Actions calls this every few minutes).
Compares with the last saved state and sends an ntfy push on any change.
Settings come from GitHub secrets: TRACKING_URL and NTFY_TOPIC.
"""

import json
import os
import urllib.request

TRACKING_URL = os.environ["TRACKING_URL"]
NTFY_TOPIC = os.environ["NTFY_TOPIC"]
STATE_FILE = "state.json"
ERROR_ALERT_AFTER = 6  # consecutive failed checks before warning you

TRANSLATIONS = {
    "已到海外仓库，待出库派送": "At Toronto warehouse, awaiting dispatch",
    "派送中": "Out for delivery",
    "已签收": "Delivered / signed for",
    "已出库": "Left the warehouse",
    "已派送": "Dispatched",
}


def notify(title, message, priority="default"):
    req = urllib.request.Request(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=message.encode("utf-8"),
        headers={"Title": title, "Priority": priority, "Tags": "package"},
        method="POST",
    )
    urllib.request.urlopen(req, timeout=20)


def translate(text):
    for zh, en in TRANSLATIONS.items():
        if zh in text:
            return f"{en} ({text})"
    return text


def fetch():
    req = urllib.request.Request(
        TRACKING_URL,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.yingmei5656.com/"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8"))
    if data.get("status") != 1:
        raise RuntimeError(f"Tracking server error: {data.get('info')}")
    s = data["data"]["shipment"]
    return {
        "status": s.get("status"),
        "pod": bool(s.get("pod")),
        "courier": s.get("outer_carrier_code") or "",
        "courier_number": s.get("outer_carrier_tracking_number") or "",
        "ext_number": s.get("ext_number") or "",
        "traces": [[t["time"], t["info"]] for t in s.get("traces", [])],
    }


def describe_changes(old, new):
    changes = []
    old_traces = {tuple(t) for t in old["traces"]}
    for t in new["traces"]:
        if tuple(t) not in old_traces:
            changes.append(f"NEW SCAN {t[0]}: {translate(t[1])}")
    for key, label in [
        ("status", "Status"),
        ("courier", "Courier"),
        ("courier_number", "Courier tracking number"),
        ("ext_number", "External number"),
    ]:
        if old[key] != new[key]:
            changes.append(f"{label}: '{old[key]}' -> '{new[key]}'")
    if not old["pod"] and new["pod"]:
        changes.append("DELIVERED (proof of delivery recorded)")
    return changes


def main():
    state = {}
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)

    try:
        current = fetch()
    except Exception as e:
        state["failures"] = state.get("failures", 0) + 1
        print(f"Check failed ({state['failures']} in a row): {e}")
        if state["failures"] == ERROR_ALERT_AFTER:
            notify("Shipment watcher problem", f"Tracking checks keep failing: {e}")
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        return

    last = state.get("last")
    if last is None:
        latest = current["traces"][0] if current["traces"] else ["", "no scans"]
        msg = f"Watching started. Latest scan {latest[0]}: {translate(latest[1])}"
        print(msg)
        notify("Shipment watcher started", msg, "low")
    else:
        changes = describe_changes(last, current)
        if changes:
            msg = "\n".join(changes)
            print("CHANGE:\n" + msg)
            notify("SHIPMENT UPDATE - YMKJWL10624973", msg, "high")
        else:
            print("No change.")

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"last": current, "failures": 0}, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
