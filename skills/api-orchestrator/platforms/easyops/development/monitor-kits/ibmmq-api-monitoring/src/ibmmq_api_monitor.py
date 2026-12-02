#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""通过 IBM MQ REST Admin API 采集队列、通道、监听器和队列管理器指标。"""
from __future__ import print_function
import base64, json, logging, os, re, ssl, sys, time, traceback
try:
    from urllib.request import Request, urlopen
except ImportError:
    from urllib2 import Request, urlopen

LOG = logging.getLogger("ibmmq_api_monitor")
DIM = ("ibmmqInstanceId", "qmgrName", "hostIp", "installPath")

def env(name, default=""):
    value = os.environ.get("EASYOPS_COLLECTOR_" + name)
    return default if value is None or str(value).strip() in ("", "null", "none", "undefined") else str(value).strip()

def setup():
    logging.basicConfig(level=getattr(logging, env("logLevel", "ERROR").upper(), logging.ERROR), format="%(asctime)s %(levelname)s IBMMQ_API %(message)s")

def emit(name, value, extra=None):
    dims = {"ibmmqInstanceId": env("instanceId"), "qmgrName": env("qmgrName"), "hostIp": env("hostIp"), "installPath": "api"}
    if extra: dims.update(extra)
    return {"name": name, "dims": dims, "vals": [{"value": value, "time": int(time.time() * 1000)}]}

def api_get(base, path, auth, verify, timeout):
    url = base.rstrip("/") + "/" + path.lstrip("/")
    request = Request(url, headers={"Accept": "application/json", "Authorization": "Basic " + auth})
    context = None if verify else ssl._create_unverified_context()
    response = urlopen(request, timeout=timeout, context=context) if context is not None else urlopen(request, timeout=timeout)
    raw = response.read()
    if isinstance(raw, bytes): raw = raw.decode("utf-8", "replace")
    LOG.debug("[api_get] path=%s status=%s bytes=%s", path, getattr(response, "status", 200), len(raw))
    return json.loads(raw) if raw else {}

def items(value):
    if isinstance(value, list): return value
    if isinstance(value, dict):
        for key in ("items", "queue", "queues", "channels", "listeners", "qmgrs", "queueManagers"):
            if isinstance(value.get(key), list): return value[key]
    return []

def number(obj, *keys):
    for key in keys:
        value = obj.get(key)
        try: return float(value)
        except (TypeError, ValueError): pass
    return 0.0

def main():
    setup()
    base, qmgr = env("apiBaseUrl"), env("qmgrName")
    if not base or not qmgr: raise ValueError("[main] apiBaseUrl和qmgrName不能为空")
    timeout = max(1, min(60, int(env("commandTimeout", "10"))))
    auth = base64.b64encode((env("username") + ":" + env("password")).encode("utf-8"))
    if not isinstance(auth, str): auth = auth.decode("ascii")
    verify = env("verifyTls", "true").lower() not in ("0", "false", "no")
    root = "qmgr/" + qmgr
    result = [emit("ibmmq_collect_success", 1), emit("ibmmq_discovery_success", 1)]
    failed = 0
    try:
        qmgr_data = api_get(base, root, auth, verify, timeout)
        status = str(qmgr_data.get("status", qmgr_data.get("state", "RUNNING"))).upper()
        result += [emit("ibmmq_qmgr_count", 1), emit("ibmmq_qmgr_status", 1 if status in ("RUNNING", "STARTED", "ACTIVE") else 0)]
    except Exception:
        failed += 1; LOG.exception("[main] qmgr request failed")
    queue_filter = re.compile(env("queueFilter", ".*"))
    include_system = env("includeSystemQueues", "false").lower() in ("1", "true", "yes")
    try:
        queues = [x for x in items(api_get(base, root + "/queue", auth, verify, timeout)) if include_system or not str(x.get("name", x.get("queueName", ""))).startswith("SYSTEM.")]
        queues = [x for x in queues if queue_filter.search(str(x.get("name", x.get("queueName", ""))))]
        depth = sum(number(x, "curdepth", "currentDepth", "CURDEPTH") for x in queues)
        max_depth = sum(number(x, "maxdepth", "maxDepth", "MAXDEPTH") for x in queues)
        result += [emit("ibmmq_queue_total", len(queues)), emit("ibmmq_queue_depth_total", depth), emit("ibmmq_queue_max_depth", max_depth), emit("ibmmq_queue_max_usage_percent", depth * 100 / max_depth if max_depth else 0)]
        for queue in queues:
            name = str(queue.get("name", queue.get("queueName", "")))
            current, maximum = number(queue, "curdepth", "currentDepth", "CURDEPTH"), number(queue, "maxdepth", "maxDepth", "MAXDEPTH")
            extra = {"queueName": name}
            result += [emit("ibmmq_queue_current_depth", current, extra), emit("ibmmq_queue_max_depth_config", maximum, extra), emit("ibmmq_queue_usage_percent", current * 100 / maximum if maximum else 0, extra), emit("ibmmq_queue_input_handles", number(queue, "ipprocs", "inputHandles"), extra), emit("ibmmq_queue_output_handles", number(queue, "opprocs", "outputHandles"), extra)]
    except Exception:
        failed += 1; LOG.exception("[main] queue request failed")
    for resource, total_name, running_name, state_keys in (("listener", "ibmmq_listener_total", "ibmmq_listener_running_count", ("status", "state")), ("channel", "ibmmq_channel_total", "ibmmq_channel_running_count", ("status", "state"))):
        try:
            values = items(api_get(base, root + "/" + resource, auth, verify, timeout))
            running = sum(1 for x in values if str(next((x.get(k) for k in state_keys if x.get(k) is not None), "")).upper() in ("RUNNING", "RUNNING ", "ACTIVE"))
            result += [emit(total_name, len(values)), emit(running_name, running)]
        except Exception:
            failed += 1; LOG.exception("[main] %s request failed", resource)
    result.append(emit("ibmmq_sc_command_success", 1 if failed == 0 else 0))
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))

if __name__ == "__main__":
    try: main()
    except Exception:
        setup(); LOG.exception("[main] collection failed"); print("COLLECT_ERROR: " + traceback.format_exc())
