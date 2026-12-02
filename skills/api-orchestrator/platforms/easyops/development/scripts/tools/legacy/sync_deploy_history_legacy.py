#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同步部署历史到 EasyOps CMDB。

平台工具运行时可注入同名全局变量；本地运行使用环境变量。Cookie 只从
EASYOPS_DEPLOY_COOKIE 读取，禁止把凭证写入脚本或输出。
"""
import json
import logging
import os
import sys
import time
import traceback
from datetime import datetime
try:
    from urllib.parse import urlencode
except ImportError:  # pragma: no cover
    from urllib import urlencode
try:
    import requests
except ImportError:
    requests = None
try:
    from urllib.request import Request, urlopen
    from urllib.parse import urlencode
except ImportError:
    from urllib2 import Request, urlopen
    from urllib import urlencode

LOG = logging.getLogger("sync_deploy_history")
TOPICS = ("instance.deploy,instance.deployStrategy,instance.start,instance.restart,"
          "instance.checkPackage,instance.stop,instance.uninstall,instance.fileDelivery,"
          "instance.fileUninstall,instance.deploy.config,instance.deployStrategy.config")

class EasyOpsApi(object):
    """轻量 EasyOps SDK 风格客户端：封装认证、请求和 CMDB 资源方法。"""
    def __init__(self, base_url, org, user, cookie):
        self.base_url = base_url.rstrip("/")
        self.headers = {"Accept": "application/json", "Content-Type": "application/json",
                        "org": str(org), "user": str(user), "lang": "zh"}
        if cookie:
            self.headers["Cookie"] = cookie

    def _request(self, method, path, **kwargs):
        headers = dict(self.headers)
        headers.update(kwargs.pop("headers", {}) or {})
        params = kwargs.pop("params", {}) or {}
        url = self.base_url + path
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params)
        body = kwargs.pop("json", None)
        if body is not None:
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = Request(url, data=body, headers=headers)
        req.get_method = lambda: method
        response = urlopen(req, timeout=kwargs.pop("timeout", 60))
        payload = json.loads(response.read().decode("utf-8"))
        if payload.get("code", 0) not in (0, None):
            raise RuntimeError("EasyOps API %s %s: %s" % (method, path, payload))
        return payload

    def list_operation_logs(self, start_time, end_time, page_size):
        page, result = 1, []
        while page <= 1000:
            params = {"start_time": start_time, "end_time": end_time, "page": page,
                      "pageSize": page_size, "system": "deploy", "user": "", "status": "",
                      "query": "", "ctime_order": "desc", "topic": TOPICS,
                      "maxResults": page_size, "nextToken": "", "app_name": "",
                      "business": "", "operator": "", "target_name": ""}
            payload = self._request("GET", "/next/api/gateway/notify.oplog.ListOperationLog/operation/log",
                                    params=params, timeout=30)
            data = payload.get("data") or {}
            rows = data.get("list") or data.get("items") or []
            result.extend(rows)
            token = data.get("nextToken")
            if not rows or (not token and len(rows) < int(page_size)):
                break
            page += 1
        return result

    def import_instances(self, model_id, rows):
        payload = json.dumps(rows, ensure_ascii=False).encode("utf-8")
        boundary = "----easyops-deploy-history"
        body = ("--%s\r\nContent-Disposition: form-data; name=\"keys[0]\"\r\n\r\noplog_id\r\n" % boundary).encode("utf-8")
        body += ("--%s\r\nContent-Disposition: form-data; name=\"attachment\"; filename=\"deploy_history.json\"\r\nContent-Type: application/json\r\n\r\n" % boundary).encode("utf-8") + payload
        body += ("\r\n--%s--\r\n" % boundary).encode("utf-8")
        headers = dict((k,v) for k,v in self.headers.items() if k != "Content-Type")
        headers["Content-Type"] = "multipart/form-data; boundary=%s" % boundary
        req = Request(self.base_url + "/import/object/%s/instance/json" % model_id, data=body, headers=headers)
        response = urlopen(req, timeout=60); result=json.loads(response.read().decode("utf-8"))
        if result.get("code",0) not in (0,None): raise RuntimeError("[import_instances] %s" % result)
        failures=[x for x in (result.get("data") or []) if x.get("code",0)!=0]
        if failures: raise RuntimeError("[import_instances] 导入失败: %s" % failures)
        return result

    def find_expired_instances(self, model_id, cutoff):
        payload = self._request("POST", "/v3/object/%s/instance/_search" % model_id,
                                json={"fields": ["instanceId", "operation_time"],
                                      "page": 1, "page_size": 3000,
                                      "query": {"operation_time": {"$lt": cutoff}}})
        return ((payload.get("data") or {}).get("list") or [])

    def delete_instances(self, model_id, instance_ids):
        return self._request("DELETE", "/object/%s/instance_batch" % model_id,
                             params={"instanceIds": ";".join(instance_ids)})

def _value(name, default=""):
    value = globals().get(name)
    if value in (None, ""):
        value = os.environ.get("EASYOPS_" + name.upper(), default)
    return value

def _pick(item, *names):
    for name in names:
        value = item.get(name)
        if value not in (None, ""):
            return value
    return ""

def _flatten(item):
    """兼容 notify 返回的顶层、ext_info、extra 三种字段位置。"""
    out = {}
    for key, value in item.items():
        if not isinstance(value, dict):
            out[key] = value
    for nested_name in ("ext_info", "extra", "detail", "data"):
        nested = item.get(nested_name)
        if isinstance(nested, dict):
            for key, value in nested.items():
                out.setdefault(key, value)
    return out

def _normalize(item):
    raw = _flatten(item)
    log_id = _pick(raw, "id", "operation_id", "event_id", "oplog_id", "logId")
    if not log_id:
        # 没有服务端 ID 时构造稳定键，避免同一日志重复写入。
        log_id = "%s:%s:%s" % (_pick(raw, "ctime", "mtime", "time"),
                                _pick(raw, "target_id", "targetId", "target_name"),
                                _pick(raw, "operator", "user"))
    def text(*keys):
        value = _pick(raw, *keys)
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, sort_keys=True)
        return value
    return {
        "oplog_id": str(log_id),
        "operation_time": text("ctime", "mtime", "time", "created_at"),
        "status": text("status", "result", "state"),
        "operator": text("operator", "user", "username"),
        "application": text("app_name", "appName", "application", "business"),
        "target_name": text("target_name", "targetName", "target"),
        "operation_type": text("topic", "operation", "action", "type"),
        "request_id": text("request_id", "requestId", "trace_id", "traceId"),
        "detail": text("message", "detail", "content", "description"),
        "source_json": json.dumps(item, ensure_ascii=False, sort_keys=True),
    }

def agent_config():
    import yaml
    path = r"C:\easyops\agent\easyAgent\conf\conf.yaml" if os.name == "nt" else "/usr/local/easyops/agent/easyAgent/conf/conf.yaml"
    with open(path) as stream:
        config = yaml.safe_load(stream)
    groups = (config.get("command") or {}).get("server_groups") or []
    hosts = (groups[0].get("hosts") or []) if groups else []
    host = (hosts[0].get("ip") if hosts else "") or ""
    host = host.split(",")[0].strip()
    org = str((config.get("base") or {}).get("client_id") or "").strip()
    if not host or not org:
        raise RuntimeError("Agent配置缺少 command.server_groups.hosts.ip 或 base.client_id")
    return host, org

def fetch_logs(base_url, org, start_time, end_time, page_size, cookie):
    return EasyOpsApi(base_url, org, "easyops", cookie).list_operation_logs(start_time, end_time, page_size)

def import_instances(base_url, org, user, model_id, rows, cookie):
    return EasyOpsApi(base_url, org, user, cookie).import_instances(model_id, rows)

def _cutoff(retention_years):
    """按自然年计算保留边界，默认 5 年。"""
    now = datetime.utcnow()
    try:
        years = max(1, int(retention_years))
    except (TypeError, ValueError):
        years = 5
    try:
        return now.replace(year=now.year - years)
    except ValueError:  # 2 月 29 日
        return now.replace(month=2, day=28, year=now.year - years)

def cleanup_expired(base_url, org, user, model_id, retention_years, cookie):
    """查找并删除超过保留期的实例；返回删除统计。"""
    cutoff = _cutoff(retention_years)
    api = EasyOpsApi(base_url, org, user, cookie)
    rows = api.find_expired_instances(model_id, cutoff.strftime("%Y-%m-%d %H:%M:%S"))
    ids = [str(row.get("instanceId")) for row in rows if row.get("instanceId")]
    deleted = 0
    failed = []
    for offset in range(0, len(ids), 100):
        batch = ";".join(ids[offset:offset + 100])
        delete_payload = api.delete_instances(model_id, ids[offset:offset + 100])
        batch_failed = ((delete_payload.get("data") or {}).get("deleteFailedInstances") or [])
        failed.extend(batch_failed)
        deleted += len(ids[offset:offset + 100]) - len(batch_failed)
    return {"cutoff": cutoff.strftime("%Y-%m-%d %H:%M:%S"), "matched": len(ids),
            "deleted": max(0, deleted), "failed": failed}

def main():
    try:
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        start = _value("START_TIME", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 30 * 86400)))
        end = _value("END_TIME", now)
        host, org = agent_config()
        base = "http://%s:8069" % host
        cmdb = "http://%s:8079" % host
        user = _value("USER", "easyops")
        model = _value("MODEL_ID", "DEPLOY_HISTORY")
        size = int(_value("PAGE_SIZE", "100"))
        retention_years = _value("RETENTION_YEARS", "5")
        logs = fetch_logs(base, org, start, end, size, _value("DEPLOY_COOKIE", ""))
        rows = [_normalize(item) for item in logs]
        result = import_instances(cmdb, org, user, model, rows, _value("DEPLOY_COOKIE", "")) if rows else {"data": {}}
        cleanup = cleanup_expired(cmdb, org, user, model, retention_years, _value("DEPLOY_COOKIE", ""))
        output = {"ok": True, "fetched": len(logs), "imported": len(rows), "cleanup": cleanup, "result": result}
        print(json.dumps(output, ensure_ascii=False))
        return 0
    except Exception as exc:
        LOG.error("[sync_deploy_history] %s\n%s", exc, traceback.format_exc())
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1

if __name__ == "__main__":
    sys.exit(main())
