import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

PLATFORM = Path(__file__).resolve().parents[3]
VALIDATOR = PLATFORM / "development/scripts/validate_monitor_kit.py"
WORKTREE_ROOT = Path(__file__).resolve().parents[7]


def validator():
    spec = importlib.util.spec_from_file_location("validate_monitor_kit_test", VALIDATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def zip_kit(root, target, top):
    """把套件目录打成 ZIP：单根目录 top（须等于 plugin.yaml 的 name）、目录条目先于文件（校验器对 ZIP 的结构要求）。"""
    root = Path(root)
    with zipfile.ZipFile(str(target), "w") as archive:
        directories = [root] + sorted(path for path in root.rglob("*") if path.is_dir())
        files = sorted(path for path in root.rglob("*") if path.is_file())
        for path in directories + files:
            relative = path.relative_to(root).as_posix()
            name = top + ("" if relative == "." else "/" + relative)
            info = zipfile.ZipInfo(name + ("/" if path.is_dir() else ""), (1980, 1, 1, 0, 0, 0))
            info.external_attr = (stat.S_IFDIR | 0o755 if path.is_dir() else stat.S_IFREG | 0o664) << 16
            archive.writestr(info, b"" if path.is_dir() else path.read_bytes())
    return target


class MonitorKitValidatorTests(unittest.TestCase):
    def test_required_manual_password_cannot_use_secret_reference(self):
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            (root / "plugin.yaml").write_text(
                "name: test-kit\nversion: 1.0.0\nparamDefine:\n"
                "    - {name: accessKey, valueType: password, defaultValue: \"\", optional: false, isFromSecret: true, isEncrypt: true}\n",
                encoding="utf-8",
            )
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("缺少配套secretName参数", str(context.exception))

    def test_manual_plaintext_with_encrypt_flag_rejected(self):
        """非Secret引用却 isEncrypt=true（明文直存+加密标志）：下发 decrypt 必炸，校验器阻断。"""
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            (root / "plugin.yaml").write_text(
                "name: test-kit\nversion: 1.0.0\nparamDefine:\n"
                "    - {name: passwordText, valueType: string, defaultValue: \"\", optional: false, isFromSecret: false, isEncrypt: true}\n",
                encoding="utf-8",
            )
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("illegal base64 data", str(context.exception))

    def test_manual_credential_plain_string_passes(self):
        """手填凭证唯一口径：string + isFromSecret=false + isEncrypt=false 校验通过。"""
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            (root / "plugin.yaml").write_text(
                "name: test-kit\nversion: 1.0.0\nparamDefine:\n"
                "    - {name: passwordText, valueType: string, defaultValue: \"\", optional: false, isFromSecret: false, isEncrypt: false}\n",
                encoding="utf-8",
            )
            (root / "origin_metric.json").write_text(json.dumps([{"key": "m", "labels": []}]), encoding="utf-8")
            (root / "metric_set.json").write_text(json.dumps([{"name": "s"}]), encoding="utf-8")
            (root / "alias_metric.json").write_text(json.dumps([
                {"name": "m", "objectId": "HOST", "dataType": "double", "type": "normal", "displayName": "运行状态",
                 "dims": [], "metricSet": ["s"], "originalMetrics": ["m"]}
            ]), encoding="utf-8")
            self.assertIn("目录校验通过", module.validate_dir(root))

    def test_metric_set_must_be_object_array(self):
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            (root / "plugin.yaml").write_text("name: test-kit\nversion: 1.0.0\n", encoding="utf-8")
            (root / "origin_metric.json").write_text(json.dumps([{"key": "metric"}]), encoding="utf-8")
            (root / "metric_set.json").write_text(json.dumps(["基础指标"]), encoding="utf-8")
            (root / "alias_metric.json").write_text(json.dumps([{
                "name": "metric", "objectId": "HOST", "dataType": "double", "type": "gauge",
                "dims": [], "metricSet": ["基础指标"], "originalMetrics": ["metric"],
            }]), encoding="utf-8")
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("metric_set.json[0] 必须是包含非空 name 的对象", str(context.exception))

    def test_python_source_cannot_use_non_ascii_json_output(self):
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            (root / "plugin.yaml").write_text("name: test-kit\nversion: 1.0.0\n", encoding="utf-8")
            source = root / "src/collector.py"
            source.parent.mkdir()
            source.write_text("print(json.dumps(data, ensure_ascii=False))\n", encoding="utf-8")
            source.with_suffix(".orig").write_text("print(json.dumps(data, ensure_ascii=False))\n", encoding="utf-8")
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("ensure_ascii=False", str(context.exception))

    def test_python_source_cannot_use_future_import(self):
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            (root / "plugin.yaml").write_text("name: test-kit\nversion: 1.0.0\n", encoding="utf-8")
            source = root / "src/collector.py"
            source.parent.mkdir()
            source.write_text("from __future__ import division\n", encoding="utf-8")
            source.with_suffix(".orig").write_text("from __future__ import division\n", encoding="utf-8")
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("from __future__", str(context.exception))

    def test_python_source_cannot_write_debug_log_file(self):
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            (root / "plugin.yaml").write_text("name: test-kit\nversion: 1.0.0\n", encoding="utf-8")
            source = root / "src/collector.py"
            source.parent.mkdir()
            source.write_text("debugLogPath = cache_dir + \".debug.log\"\n", encoding="utf-8")
            source.with_suffix(".orig").write_text("debugLogPath = cache_dir + \".debug.log\"\n", encoding="utf-8")
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("主机侧DEBUG日志文件", str(context.exception))

    # ---- .py 比 .orig 多一段「参数注入段」（构建脚本拼在文件头之后；物理服务器IPMI监控的做法，2026-12-31 用户确认允许）----

    HEADER = "#!/usr/bin/env python\n"
    CODING = "# -*- coding: utf-8 -*-\n"
    BODY = 'import json\nprint(json.dumps({"ok": 1}))\n'
    INJECTION = 'import os\nip = os.environ.get("EASYOPS_COLLECTOR_ip")\n'

    def write_script_kit(self, root, py_text, orig_text, params="ip"):
        """一个最小套件：plugin.yaml 里按行内写法定义 params（逗号分隔），src/collector.py 与 .orig 用给定的内容，其余文件合法。"""
        (root / "plugin.yaml").write_text("\n".join(
            ["name: test-kit", "version: 1.0.0", "paramDefine:"]
            + ['    - {name: %s, valueType: string, defaultValue: ""}' % name for name in params.split(",") if name]) + "\n", encoding="utf-8")
        (root / "origin_metric.json").write_text(json.dumps([{"key": "m", "labels": []}]), encoding="utf-8")
        (root / "metric_set.json").write_text(json.dumps([{"name": "s"}]), encoding="utf-8")
        (root / "alias_metric.json").write_text(json.dumps([
            {"name": "m", "objectId": "HOST", "dataType": "double", "type": "normal", "displayName": "运行状态",
             "dims": [], "metricSet": ["s"], "originalMetrics": ["m"]}]), encoding="utf-8")
        source = root / "src/collector.py"
        source.parent.mkdir()
        source.write_text(py_text, encoding="utf-8")
        source.with_suffix(".orig").write_text(orig_text, encoding="utf-8")

    def injected_kit(self, temporary, py_text, orig_text, params="ip"):
        root = Path(temporary) / "kit"
        root.mkdir()
        self.write_script_kit(root, py_text, orig_text, params)
        return root

    def test_python_source_with_param_injection_after_header_passes(self):
        """.py = .orig 的文件头 + 「import os + name = os.environ.get("EASYOPS_COLLECTOR_name")」+ .orig 正文：算同一版本源码。"""
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = self.injected_kit(temporary, self.HEADER + self.CODING + self.INJECTION + self.BODY, self.HEADER + self.CODING + self.BODY)
            self.assertIn("目录校验通过", module.validate_dir(root))

    def test_injected_source_with_any_other_change_is_rejected(self):
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = self.injected_kit(temporary, self.HEADER + self.CODING + self.INJECTION + self.BODY.replace('"ok": 1', '"ok": 2'),
                                     self.HEADER + self.CODING + self.BODY)
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("内容不一致", str(context.exception))

    def test_param_injection_before_coding_line_is_rejected(self):
        """注入段插在编码声明之前：Python 2 的编码声明必须在前两行，不算合规的注入形态。"""
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = self.injected_kit(temporary, self.HEADER + self.INJECTION + self.CODING + self.BODY,
                                     self.HEADER + self.CODING + self.BODY)
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("内容不一致", str(context.exception))

    def test_param_injection_without_import_os_is_rejected(self):
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = self.injected_kit(temporary, self.HEADER + self.CODING + self.INJECTION.replace("import os\n", "") + self.BODY,
                                     self.HEADER + self.CODING + self.BODY)
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("内容不一致", str(context.exception))

    def test_param_injection_may_have_blank_lines_around_it(self):
        """平台导出包的两种真实形态：注入段前有一个空行（物理服务器Redfish监控）、注入段后有一个空行（物理服务器SNMP监控）。
        空白行不算正文差异，其余正文仍须逐行相同。"""
        module = validator()
        cases = [
            (self.HEADER + self.CODING + "\n" + self.INJECTION + "\n" + self.BODY, self.HEADER + self.CODING + "\n" + self.BODY),
            (self.HEADER + self.CODING + self.INJECTION + "\n" + self.BODY, self.HEADER + self.CODING + self.BODY),
        ]
        for py_text, orig_text in cases:            # 每个形态各用一个临时目录（injected_kit 要新建目录）
            with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
                root = self.injected_kit(temporary, py_text, orig_text)
                self.assertIn("目录校验通过", module.validate_dir(root))

    def test_param_injection_must_read_a_defined_param(self):
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = self.injected_kit(temporary, self.HEADER + self.CODING + self.INJECTION + self.BODY,
                                     self.HEADER + self.CODING + self.BODY, params="port")
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("没有定义的参数 ['ip']", str(context.exception))

    def test_param_injection_line_must_read_its_own_name(self):
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = self.injected_kit(temporary, self.HEADER + self.CODING
                                     + 'import os\nip = os.environ.get("EASYOPS_COLLECTOR_port")\n' + self.BODY,
                                     self.HEADER + self.CODING + self.BODY, params="ip,port")
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("内容不一致", str(context.exception))

    def test_hub_ipmi_kit_passes_with_param_injection(self):
        """hub 里的物理服务器IPMI监控成品：.py 由 .orig 加参数注入段生成，要通过校验。"""
        module = validator()
        packages = sorted((PLATFORM / "hub/monitor-kits").glob("监控套件_物理服务器IPMI监控_*.zip"))
        self.assertTrue(packages, "hub 里找不到物理服务器IPMI监控的成品包")
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            cwd = os.getcwd()
            os.chdir(temporary)                 # validate_zip 会在当前目录建临时目录
            try:
                self.assertIn("目录校验通过", module.validate_zip(packages[-1]))
            finally:
                os.chdir(cwd)

    def test_alias_dimensions_must_match_origin_labels(self):
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            (root / "plugin.yaml").write_text("name: test-kit\nversion: 1.0.0\n", encoding="utf-8")
            (root / "origin_metric.json").write_text(json.dumps([{"key": "metric", "labels": ["host", "port"]}]), encoding="utf-8")
            (root / "metric_set.json").write_text(json.dumps([{"name": "基础指标"}]), encoding="utf-8")
            (root / "alias_metric.json").write_text(json.dumps([{
                "name": "metric", "objectId": "HOST", "dataType": "double", "type": "gauge",
                "dims": [{"dimName": "host"}], "metricSet": ["基础指标"], "originalMetrics": ["metric"],
            }]), encoding="utf-8")
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("维度", str(context.exception))

    @staticmethod
    def write_metricbeat_kit(root, alert_metric, alias_source=None, origin_dim="snmp.netware.cpu_name"):
        """metricbeat 型套件的最小定义（照通用交换机监控的写法）。

        原始指标键带点、labels 为空、维度写在 tagDefine；别名指标名是下划线形式，
        维度用 originDimName 对应原始指标标签。告警 metricName 由调用方指定。
        """
        (root / "plugin.yaml").write_text("name: test-kit\nversion: 1.2.0\n", encoding="utf-8")
        (root / "origin_metric.json").write_text(json.dumps([
            {"key": "snmp.netware.cpu", "labels": [], "tagDefine": [{"name": "snmp.netware.cpu_name", "readOnly": False}]},
        ]), encoding="utf-8")
        (root / "metric_set.json").write_text(json.dumps([{"name": "netware"}]), encoding="utf-8")
        (root / "alias_metric.json").write_text(json.dumps([{
            "name": "snmp_netware_cpu_utilization", "objectId": "SWITCH@ONEMODEL", "dataType": "double", "type": "normal",
            "displayName": "CPU使用率",
            "dims": [{"dimDisplayName": "CPU名称", "dimName": "snmp_netware_cpu_name", "isArray": False, "originDimName": origin_dim}],
            "metricSet": ["netware"], "originalMetrics": [alias_source or "snmp.netware.cpu"],
        }]), encoding="utf-8")
        (root / "alertRule").mkdir()
        (root / "alertRule" / "test-kit.json").write_text(json.dumps({
            "name": "test-kit默认告警模板", "objectId": "SWITCH@ONEMODEL", "priority": 50, "_rule_name_format": "test-kit",
            "alertConditionStrategy": [{
                "name": "s", "instanceId": "i", "objectId": "SWITCH@ONEMODEL", "conditionType": "metricThreshold",
                "multiConditions": [{"metricName": alert_metric}], "upgradeCondition": {"enable": False},
            }],
            "cmdbInstanceStrategy": [],
        }), encoding="utf-8")

    def test_alert_may_reference_alias_name_in_metricbeat_kit(self):
        """metricbeat 型套件的告警引用下划线别名指标名（平台存储字段），原始键带点，两者都算已定义。"""
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            self.write_metricbeat_kit(root, "snmp_netware_cpu_utilization")
            self.assertIn("目录校验通过", module.validate_dir(root))

    def test_alert_may_reference_origin_key(self):
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            self.write_metricbeat_kit(root, "snmp.netware.cpu")
            self.assertIn("目录校验通过", module.validate_dir(root))

    def test_alert_with_undefined_metric_is_rejected(self):
        """既不是原始指标键也不是别名指标名：仍然阻断。"""
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            self.write_metricbeat_kit(root, "snmp_netware_not_defined_anywhere")
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("引用了未定义指标", str(context.exception))

    def test_alias_cannot_reference_another_alias(self):
        """放宽的只是告警引用；别名的 originalMetrics 仍必须是原始指标键。"""
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            self.write_metricbeat_kit(root, "snmp_netware_cpu_utilization", alias_source="snmp_netware_cpu_utilization")
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("引用了未定义原始指标", str(context.exception))

    def test_metricbeat_alias_dimension_mismatch_is_rejected(self):
        """维度可以写在 tagDefine、用 originDimName 对应，但对不上仍然阻断。"""
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            self.write_metricbeat_kit(root, "snmp_netware_cpu_utilization", origin_dim="snmp.netware.another_name")
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("维度", str(context.exception))

    # ---- 条件关系为「且」的条件策略（2026-12-16）----
    def write_and_kit(self, root, strategy):
        """脚本型套件的最小定义 + 一条 and 规则。strategy 由调用方改写以覆盖各种坏形态。"""
        (root / "plugin.yaml").write_text("name: test-kit\nversion: 1.0.0\n", encoding="utf-8")
        (root / "origin_metric.json").write_text(json.dumps([
            {"key": "m_port_oper_status", "labels": ["port_name"]},                 # 状态码（数值）
            {"key": "m_port_oper_state", "labels": ["port_name"]},                  # 实际状态（文本）
        ]), encoding="utf-8")
        (root / "metric_set.json").write_text(json.dumps([{"name": "端口指标"}]), encoding="utf-8")
        (root / "alias_metric.json").write_text(json.dumps([{
            "name": "m_port_oper_status", "objectId": "SWITCH@ONEMODEL", "dataType": "double", "type": "normal",
            "displayName": "端口运行状态",
            "dims": [{"dimName": "port_name", "dimDisplayName": "端口名称"}], "metricSet": ["端口指标"],
            "originalMetrics": ["m_port_oper_status"],
        }]), encoding="utf-8")
        (root / "alertRule").mkdir()
        (root / "alertRule" / "test-kit.json").write_text(json.dumps({
            "name": "test-kit端口状态告警模板", "objectId": "SWITCH@ONEMODEL", "priority": 50, "_rule_name_format": "test-kit",
            "alertConditionStrategy": [strategy], "cmdbInstanceStrategy": [],
        }, ensure_ascii=False), encoding="utf-8")

    def and_strategy(self):
        return {
            "name": "s", "instanceId": "i", "objectId": "SWITCH@ONEMODEL", "conditionType": "metricThreshold",
            "conditionsOperator": "and", "alertCount": 1, "detectWindow": 1, "recoverCount": 0,
            "alertInterval": 60, "effectiveTime": {"type": "static"}, "upgradeCondition": {"enable": False},
            "multiConditions": [{"metricName": "m_port_oper_status", "alertDims": [], "mode": "static"},
                                {"metricName": "m_port_oper_state", "alertDims": [], "mode": "static"}],
            "andConditions": [{"level": "warning", "metrics": [
                {"name": "m_port_oper_status", "comparator": "diff", "threshold": [None, None]},
                {"name": "m_port_oper_state", "comparator": "unequal", "threshold": "up"},
            ]}],
        }

    def check_and(self, mutate=None, message=None):
        module = validator()
        strategy = self.and_strategy()
        if mutate:
            mutate(strategy)
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            self.write_and_kit(root, strategy)
            if message is None:
                self.assertIn("目录校验通过", module.validate_dir(root))
            else:
                with self.assertRaises(module.ValidationError) as context:
                    module.validate_dir(root)
                self.assertIn(message, str(context.exception))

    def test_and_strategy_with_change_and_not_normal_passes(self):
        """「状态码指标突增突降 + 实际状态指标不等于 up」的 and 策略：主指标在 multiConditions，
        条件在 andConditions，策略级 1 点触发、不恢复。"""
        self.check_and()

    def test_and_strategy_without_and_conditions_is_rejected(self):
        self.check_and(lambda s: s.__setitem__("andConditions", []), "andConditions 不能为空")

    def test_and_condition_must_reference_main_metric(self):
        self.check_and(lambda s: s["andConditions"][0]["metrics"][1].__setitem__("name", "m_port_admin_status"), "主指标之外")

    def test_same_metric_cannot_appear_twice_in_one_and_group(self):
        """2026-12-16 用户在平台上实证：同一组 and 条件里同一个指标写两条（变化 且 不等于 1）只有一条生效。
        「状态码变化」和「状态不等于正常」必须分别落在两个指标上。"""
        def same_metric(strategy):
            strategy["multiConditions"] = strategy["multiConditions"][:1]
            strategy["andConditions"][0]["metrics"][1]["name"] = "m_port_oper_status"
            strategy["andConditions"][0]["metrics"][1]["threshold"] = 1
        self.check_and(same_metric, u"出现了多次")

    def test_strategy_name_must_be_unique_in_one_rule(self):
        """一条规则可以有多组条件策略，但策略名不能重复（平台导入会拒绝）。"""
        module = validator()
        strategy, second = self.and_strategy(), self.and_strategy()
        second["conditionsOperator"] = "or"
        second["name"] = "regular"
        second.pop("andConditions")                                         # or 策略不带 andConditions
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            self.write_and_kit(root, strategy)
            data = json.loads((root / "alertRule" / "test-kit.json").read_text(encoding="utf-8"))
            data["alertConditionStrategy"].append(second)
            (root / "alertRule" / "test-kit.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            self.assertIn("目录校验通过", module.validate_dir(root))             # 名字不同：两组策略可以并存
            second["name"] = strategy["name"]
            (root / "alertRule" / "test-kit.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn(u"条件策略名重复", str(context.exception))

    def test_and_strategy_needs_strategy_level_counts(self):
        for key in ("alertCount", "detectWindow", "recoverCount", "alertInterval", "effectiveTime"):
            self.check_and(lambda s, key=key: s.pop(key), key)

    def test_or_strategy_must_not_carry_and_conditions(self):
        """or 规则的形态与 and 不同：条件带比较器、不带 andConditions；混写会被平台当成另一种形态解析错。"""
        self.check_and(lambda s: s.__setitem__("conditionsOperator", "or"), "却带了 andConditions")

    # ---- 包内 alertRule 的提醒（2026-12-31：新流程的套件包不再随包带告警规则，存量成品包还带）----
    def run_cli(self, target, cwd):
        return subprocess.run([sys.executable, str(VALIDATOR), str(target)], cwd=str(cwd), capture_output=True, text=True)

    def test_alert_rule_reminder_is_printed_after_result_and_is_not_a_failure(self):
        """包里有 alertRule/ 时校验通过，并在结果行后面多打一行提醒（不算失败）；去掉 alertRule/ 后不再提醒。"""
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            self.write_metricbeat_kit(root, "snmp_netware_cpu_utilization")
            self.assertTrue(module.has_alert_rule(root))
            result = self.run_cli(root, temporary)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            lines = result.stdout.rstrip("\n").split("\n")
            self.assertEqual(len(lines), 2, result.stdout)
            self.assertTrue(lines[0].startswith("目录校验通过"), lines[0])
            self.assertEqual(lines[1], module.ALERT_RULE_REMINDER)
            for needle in ("提醒：包内带有 alertRule", "新流程的套件包不再随包带告警规则", "告警内容以积木交付",
                           "formats/alert-kit/alert-policy-pieces.yaml", "存量套件下次升版时去掉"):
                self.assertIn(needle, lines[1], needle)
            # ZIP 也一样：提醒行跟在结果行后面，退出码仍是 0
            package = zip_kit(root, Path(temporary) / "监控套件_test-kit_1.2.0.zip", "test-kit")
            result = self.run_cli(package, temporary)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.rstrip("\n").split("\n"), lines)
            self.assertTrue(module.has_alert_rule(package))
            # 去掉 alertRule/（新流程的套件包）：只有结果行，没有提醒
            shutil.rmtree(str(root / "alertRule"))
            package = zip_kit(root, Path(temporary) / "监控套件_test-kit_1.2.1.zip", "test-kit")
            for target in (root, package):
                self.assertFalse(module.has_alert_rule(target))
                result = self.run_cli(target, temporary)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(result.stdout.startswith("目录校验通过"), result.stdout)
                self.assertNotIn("alertRule", result.stdout)
                self.assertEqual(result.stdout.count("\n"), 1, result.stdout)

    def test_alert_rule_content_is_still_validated_when_present(self):
        """存量成品包还带 alertRule：内容校验保留——条件引用了未定义指标照样不通过，这时也不打提醒。"""
        module = validator()
        self.assertEqual(module.ALERT_RULE_REMINDER,
                         "提醒：包内带有 alertRule——新流程的套件包不再随包带告警规则，告警内容以积木交付"
                         "（formats/alert-kit/alert-policy-pieces.yaml）；存量套件下次升版时去掉。")
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            root.mkdir()
            self.write_metricbeat_kit(root, "snmp_netware_not_defined_anywhere")
            result = self.run_cli(root, temporary)
            self.assertEqual(result.returncode, 1)
            self.assertIn("校验失败: /", result.stderr)
            self.assertIn("引用了未定义指标", result.stderr)
            self.assertNotIn("提醒", result.stdout + result.stderr)

    def test_cli_help_and_version(self):
        result = subprocess.run([sys.executable, str(VALIDATOR), "-h"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        for needle in ("套件目录或 ZIP", "alertRule", "提醒", "示例", "退出码", "--version", ".monitor-kit-validation"):
            self.assertIn(needle, result.stdout, needle)
        self.assertNotIn("xlsx", result.stdout)
        result = subprocess.run([sys.executable, str(VALIDATOR), "--version"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "validate_monitor_kit.py " + validator().VERSION)


class DisplayNameChineseTests(unittest.TestCase):
    """指标、维度别名的显示名必须是中文（2026-12-24 用户立规）：留空或写英文都拦，只有登记过的专有名词可以保留英文。"""

    @staticmethod
    def write_kit(root, origin_labels=("ip",), **overrides):
        root.mkdir()
        (root / "plugin.yaml").write_text("name: test-kit\nversion: 1.0.0\n", encoding="utf-8")
        (root / "origin_metric.json").write_text(json.dumps([{"key": "m", "labels": list(origin_labels)}]), encoding="utf-8")
        (root / "metric_set.json").write_text(json.dumps([{"name": "基础指标"}]), encoding="utf-8")
        row = {"name": "m", "objectId": "HOST", "dataType": "double", "type": "normal", "displayName": "运行状态",
               "dims": [{"dimName": "ip", "originDimName": "ip", "dimDisplayName": "设备IP"}],
               "metricSet": ["基础指标"], "originalMetrics": ["m"]}
        row.update(overrides)
        (root / "alias_metric.json").write_text(json.dumps([row], ensure_ascii=False), encoding="utf-8")

    def check(self, **overrides):
        """返回 (校验器模块, validate_dir 的结果或抛出的 ValidationError)。"""
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = Path(temporary) / "kit"
            self.write_kit(root, **overrides)
            try:
                return module, module.validate_dir(root)
            except module.ValidationError as exc:
                return module, exc

    def assert_passes(self, **overrides):
        module, result = self.check(**overrides)
        self.assertIsInstance(result, str, result)
        self.assertIn("目录校验通过", result)

    def assert_rejected(self, fragment, **overrides):
        module, result = self.check(**overrides)
        self.assertIsInstance(result, module.ValidationError, result)
        self.assertIn(fragment, str(result))

    def test_chinese_display_names_pass(self):
        self.assert_passes()

    def test_name_with_chinese_and_symbols_passes(self):
        self.assert_passes(displayName="CPU使用率(用户态 %)")

    def test_metric_display_name_empty_or_english_rejected(self):
        for display in ("", None, "cpu usage"):
            with self.subTest(display=display):
                self.assert_rejected("指标显示名不是中文", displayName=display)

    def test_registered_proper_noun_is_allowed(self):
        self.assert_passes(displayName="Domain ID")
        self.assertIn("Domain ID", validator().ENGLISH_METRIC_DISPLAY_NAMES)

    def test_dim_display_name_empty_or_english_rejected(self):
        for display in ("", None, "ip", "IP address"):
            with self.subTest(display=display):
                self.assert_rejected("维度 ip 的显示名不是中文",
                                     dims=[{"dimName": "ip", "originDimName": "ip", "dimDisplayName": display}])

    def test_dim_display_name_missing_key_rejected(self):
        self.assert_rejected("维度 ip 的显示名不是中文", dims=[{"dimName": "ip", "originDimName": "ip"}])

    def test_dim_display_name_uses_dim_name_when_origin_differs(self):
        # originDimName 是带点的原始标签时，报错里按平台存储的维度名（dimName）报
        self.assert_rejected("维度 snmp_server_cpu_name 的显示名不是中文", origin_labels=["snmp.server.cpu_name"], dims=[{
            "dimName": "snmp_server_cpu_name", "originDimName": "snmp.server.cpu_name", "dimDisplayName": ""}])

    def test_hub_monitor_kits_have_chinese_display_names(self):
        """hub 里每个带 alias_metric.json 的监控套件包都要过这条规则（存量套件 2026-12-24 已全部翻译）。"""
        module = validator()
        checked = 0
        for package in sorted((PLATFORM / "hub/monitor-kits").glob("*.zip")):
            with zipfile.ZipFile(str(package)) as archive:
                names = [name for name in archive.namelist()
                         if name.count("/") == 1 and name.endswith("/alias_metric.json")]
                if not names:
                    continue               # 一层目录下没有 alias_metric.json 的旧包不在这个用例范围内
                rows = json.loads(archive.read(names[0]).decode("utf-8"))
            checked += 1
            problems = []
            for row in rows:
                display = row.get("displayName")
                if not module.has_chinese(display) and display not in module.ENGLISH_METRIC_DISPLAY_NAMES:
                    problems.append("%s 的指标显示名 %r" % (row.get("name"), display))
                for dim in row.get("dims") or []:
                    if not module.has_chinese(dim.get("dimDisplayName")):
                        problems.append("%s 的维度 %s 显示名 %r" % (row.get("name"), dim.get("dimName"), dim.get("dimDisplayName")))
            self.assertEqual(problems, [], package.name)
        self.assertGreater(checked, 10)


EXPANDED_PARAMS = u"""name: svc-kit
version: 1.0.7
paramDefine:
- name: ip
  valueType: string
  defaultValue: $.ip
  isFromSecret: false
  isEncrypt: false
  extraArgs: null
- name: password
  valueType: password
  defaultValue: ""
  isFromSecret: true
  isEncrypt: true
metricDefine:
- name: not_a_param
  isEncrypt: true
"""


class ParamDefineParsingTests(unittest.TestCase):
    """paramDefine 的两种写法都要认：平台导出的包多是展开写法，开发目录手写的多是行内写法。
    2026-12-31 之前校验器只认行内写法——19 个存量成品包里 9 个是展开写法，它们的凭证口径检查一直没跑到
    （补上之后当场拦出 SVC监控套件 的 password 缺配套 secretName）。"""

    def test_expanded_params_are_parsed(self):
        module = validator()
        params = module.parse_params(EXPANDED_PARAMS)
        self.assertEqual([param["name"] for param in params], ["ip", "password"])
        self.assertEqual(params[0]["defaultValue"], "$.ip")
        self.assertFalse(params[0]["isFromSecret"])
        self.assertEqual(params[1]["defaultValue"], "")
        self.assertTrue(params[1]["isFromSecret"])
        self.assertTrue(params[1]["isEncrypt"])

    def test_inline_params_are_parsed(self):
        module = validator()
        params = module.parse_params(
            'paramDefine:\n  - {name: ip, valueType: string, defaultValue: "$.ip", isFromSecret: false, isEncrypt: false}\n'
            '  - {name: password, valueType: string, defaultValue: "", isFromSecret: true, isEncrypt: true}\n')
        self.assertEqual([param["name"] for param in params], ["ip", "password"])
        self.assertEqual(params[0]["defaultValue"], "$.ip")
        self.assertTrue(params[1]["isFromSecret"] and params[1]["isEncrypt"])

    def test_missing_param_define_means_no_params(self):
        self.assertEqual(validator().parse_params("name: x\nversion: 1.0.0\n"), [])

    def _kit(self, temporary, plugin_text):
        root = Path(temporary) / "kit"
        root.mkdir()
        (root / "plugin.yaml").write_text(plugin_text, encoding="utf-8")
        (root / "origin_metric.json").write_text(json.dumps([{"key": "m", "labels": []}]), encoding="utf-8")
        (root / "metric_set.json").write_text(json.dumps([{"name": "s"}]), encoding="utf-8")
        (root / "alias_metric.json").write_text(json.dumps([
            {"name": "m", "objectId": "HOST", "dataType": "double", "type": "normal", "displayName": "运行状态",
             "dims": [], "metricSet": ["s"], "originalMetrics": ["m"]}]), encoding="utf-8")
        return root

    def test_expanded_secret_param_without_secret_name_is_rejected(self):
        module = validator()
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = self._kit(temporary, EXPANDED_PARAMS)
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("缺少配套secretName参数", str(context.exception))

    def test_expanded_secret_param_with_secret_name_passes(self):
        module = validator()
        text = EXPANDED_PARAMS.replace("metricDefine:", u'- name: secretName\n  valueType: string\n  defaultValue: ""\n  display: false\n'
                                       u'  use: collectorParams\n  optional: true\n  isFromSecret: false\n  isEncrypt: false\nmetricDefine:')
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = self._kit(temporary, text)
            self.assertIn("目录校验通过", module.validate_dir(root))

    def test_expanded_dynamic_value_with_encrypt_flag_is_rejected(self):
        module = validator()
        text = EXPANDED_PARAMS.replace('  valueType: string\n  defaultValue: $.ip\n  isFromSecret: false\n  isEncrypt: false\n',
                                       '  valueType: string\n  defaultValue: $.ip\n  isFromSecret: false\n  isEncrypt: true\n')
        with tempfile.TemporaryDirectory(dir=WORKTREE_ROOT / ".local") as temporary:
            root = self._kit(temporary, text)
            with self.assertRaises(module.ValidationError) as context:
                module.validate_dir(root)
            self.assertIn("必须为false", str(context.exception))

    def test_names_outside_param_define_are_not_params(self):
        # metricDefine 里的 - name: … 不是参数：既不算参数名，也不参与凭证口径检查
        self.assertEqual([param["name"] for param in validator().parse_params(EXPANDED_PARAMS)], ["ip", "password"])


if __name__ == "__main__":
    unittest.main()
