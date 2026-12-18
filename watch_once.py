"""
Runs one tracking check (GitHub Actions calls this every few minutes).
Compares with the last saved state and sends an ntfy push on any change.
Settings come from GitHub secrets: TRACKING_URL and NTFY_TOPIC.

Note: the tracking server rejects the "YMKJWL..." number. TRACKING_URL must use
the shipment id (number=10624973) or client reference (number=M20121874).
"""

import json
import os
import sys
import urllib.request

TRACKING_URL = os.environ.get("TRACKING_URL", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
STATE_FILE = "state.json"
ERROR_ALERT_AFTER = 6  # consecutive failed checks before warning you

# Longest phrases are tried first, so specific wording wins over short fragments.
TRANSLATIONS = {
    "已到海外仓库，待出库派送": "At overseas (Toronto) warehouse, awaiting dispatch",
    "已清关完成，待到海外仓卸货": "Customs cleared, awaiting unloading at warehouse",
    "已抵达多伦多，待清关提柜": "Arrived in Toronto, awaiting customs clearance",
    "已上铁路转运": "On rail transfer",
    "已卸船，待转运": "Unloaded from ship, awaiting transfer",
    "已到港，待卸船": "Arrived at port, awaiting unloading",
    "报关中，等待报关放行": "Export customs in progress",
    "派送失败": "Delivery attempt failed",
    "派送中": "Out for delivery",
    "已签收": "Delivered / signed for",
    "签收": "Delivered / signed for",
    "已出库": "Left the warehouse",
    "已派送": "Dispatched for delivery",
    "已交付": "Handed over to courier",
    "转交": "Handed over to courier",
    "已清关": "Customs cleared",
    "清关": "Customs clearance",
    "已开船": "Ship departed",
    "已放行": "Released by customs",
    "已收货": "Received by shipper",
    "已下单": "Order created",
    "退回": "Returned",
    "异常": "Problem / exception",
}


try:  # make sure Chinese text can be printed to the log on any platform
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def log(msg):
    print(msg, flush=True)


def notify(title, message, priority="default", tags="package"):
    """Send a push. Returns True on success; never raises."""
    try:
        req = urllib.request.Request(
            f"https://ntfy.sh/{NTFY_TOPIC}",
            data=message.encode("utf-8"),
            headers={"Title": title, "Priority": priority, "Tags": tags},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            log(f"ntfy: sent '{title}' (HTTP {r.status})")
        return True
    except Exception as e:
        log(f"ntfy: FAILED to send '{title}': {e}")
        return False


def translate(text):
    for zh in sorted(TRANSLATIONS, key=len, reverse=True):
        if zh in text:
            return f"{TRANSLATIONS[zh]} [{text}]"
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
    traces = [[str(t.get("time", "")), str(t.get("info", ""))] for t in (s.get("traces") or [])]
    traces.sort(key=lambda t: t[0], reverse=True)  # newest first
    return {
        "label": s.get("self_reference") or s.get("shipment_id") or "shipment",
        "status": s.get("status") or "",
        "pod": bool(s.get("pod")),
        "courier": s.get("outer_carrier_code") or "",
        "courier_number": s.get("outer_carrier_tracking_number") or "",
        "ext_number": s.get("ext_number") or "",
        "traces": traces,
        # every other field the server sends, so ANY change gets noticed
        "other": {k: v for k, v in s.items() if k not in WATCHED_FIELDS},
    }


WATCHED_FIELDS = {"status", "pod", "outer_carrier_code", "outer_carrier_tracking_number",
                  "ext_number", "traces"}


def describe_changes(old, new):
    changes = []
    old_traces = {tuple(t) for t in old.get("traces", [])}
    for t in new["traces"]:
        if tuple(t) not in old_traces:
            changes.append(f"NEW SCAN {t[0]}: {translate(t[1])}")
    for key, label in [
        ("status", "Status"),
        ("courier", "Courier"),
        ("courier_number", "Courier tracking number"),
        ("ext_number", "External number"),
    ]:
        if old.get(key, "") != new[key]:
            changes.append(f"{label}: '{old.get(key, '')}' -> '{new[key]}'")
    if not old.get("pod") and new["pod"]:
        changes.append("DELIVERED (proof of delivery recorded)")
    if "other" in old:  # states saved before this field existed skip this check once
        old_o, new_o = old["other"], new["other"]
        for key in sorted(set(old_o) | set(new_o)):
            if old_o.get(key) != new_o.get(key):
                changes.append(f"{key}: '{old_o.get(key, '')}' -> '{new_o.get(key, '')}'")
    return changes


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        log(f"Saved state unreadable ({e}); starting fresh.")
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def main():
    if not TRACKING_URL or not NTFY_TOPIC:
        log("ERROR: TRACKING_URL and NTFY_TOPIC secrets must both be set.")
        sys.exit(1)

    state = load_state()
    log(f"Loaded state: {'yes' if state.get('last') else 'none (first run)'}, "
        f"failures so far: {state.get('failures', 0)}")

    try:
        current = fetch()
    except Exception as e:
        state["failures"] = state.get("failures", 0) + 1
        log(f"Check failed ({state['failures']} in a row): {e}")
        if state["failures"] == ERROR_ALERT_AFTER:
            if notify("Shipment watcher problem",
                      f"Tracking checks have failed {ERROR_ALERT_AFTER} times in a row: {e}",
                      "default", "warning"):
                state["alerted"] = True
        save_state(state)
        return

    latest = current["traces"][0] if current["traces"] else ["", "no scans"]
    log(f"Fetched OK: status={current['status']}, {len(current['traces'])} scans, "
        f"latest {latest[0]}: {translate(latest[1])}")

    if os.environ.get("TEST_ALERT") == "true":  # manual test from the Actions page
        notify(f"TEST - SHIPMENT UPDATE - {current['label']}",
               f"This is a test. Real alerts look like this.\n"
               f"Latest scan {latest[0]}: {translate(latest[1])}", "high")
        return  # leave saved state untouched

    last = state.get("last")
    if last is None:
        msg = (f"Watching {current['label']}. Status: {current['status']}. "
               f"Latest scan {latest[0]}: {translate(latest[1])}")
        log(msg)
        if not notify("Shipment watcher started", msg, "low"):
            return  # don't save; next run retries the "started" message
    else:
        changes = describe_changes(last, current)
        if changes:
            msg = "\n".join(changes)
            log("CHANGE:\n" + msg)
            tags = "tada,package" if current["pod"] else "package"
            if not notify(f"SHIPMENT UPDATE - {current['label']}", msg, "high", tags):
                return  # don't save; next run detects the same change and retries
        else:
            log("No change.")
        if state.get("alerted"):
            notify("Shipment watcher recovered", "Tracking checks are working again.", "low")

    save_state({"last": current, "failures": 0})


if __name__ == "__main__":
    main()
