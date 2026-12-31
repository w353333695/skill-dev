# -*- coding: utf-8 -*-
"""告警积木的最佳实践整形（development/scripts/alert_best_practice.py）对 hub/alert-policy 里全部积木的不变量。

覆盖三件事：
  1. 每个套件的条件积木都符合设计口径：按问题类型分组、等级只用 warning / critical、触发与解除按类型统一、
     每段都有事件信息 / 解除信息 / 处理建议、模板只用平台认识的变量和过滤器、条件引用的指标都由套件输出；
  2. 有构建脚本的套件：hub 里的积木文件 = 构建脚本的条件定义经整形后的结果（逐段相同）；
  3. 资源信息丰富积木与 ENRICH_DESIGN 登记一致，字段 ID 在各自模型内不重复；
  4. 规则积木：每个有套件级告警条件的模型一段，引用的积木都在、都是同一个模型的，每段告警条件恰好挂在一条规则上，
     生成的规则默认不启用，hub 里的文件 = 按现有积木生成的结果。

运行：python3 -m pytest development/tests/monitor-kits/test_alert_best_practice.py（离线，不连环境）。
"""
import importlib.util
import io
import json
import re
import sys
from collections import Counter
import unittest
from pathlib import Path

DEVELOPMENT = Path(__file__).resolve().parents[2]
PLATFORM = DEVELOPMENT.parent
sys.path.insert(0, str(DEVELOPMENT / "scripts"))
import alert_best_practice as bp  # noqa: E402
import alert_pieces  # noqa: E402

HUB = PLATFORM / "hub"
CONDITIONS = HUB / "alert-policy" / "conditions"
ENRICH = HUB / "alert-policy" / "enrich"
BUILDERS = {
    u"路由器监控": "build_router_monitor_kit.py", u"交换机监控": "build_switch_monitor_kit.py",
    u"光纤交换机监控": "build_fc_switch_monitor_kit.py", u"IBM MQ监控": "build_ibmmq_monitor_kit.py",
    u"Oracle监控": "build_oracle_monitor_kit.py", u"SVC监控套件": "build_svc_monitor_kit.py",
    u"物理服务器IPMI监控": "build_ipmi_monitor_kit.py",
}
# 没有构建脚本、由迁移脚本从旧模板取「监控什么、阈值多少」的套件
MIGRATED = [u"BCS监控", u"BWS监控", u"物理服务器Redfish监控套件", u"主机Ping监控", u"存储设备SNMP监控-存储模型",
            u"物理服务器SNMP监控", u"深信服AD负载均衡器监控", u"vCenter监控", u"主机部署实例监控", u"操作系统SNMP监控"]
ALLOWED_LEVELS = (u"warning", u"critical")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def kit_files():
    """[(套件名, 积木文件)]，只列在 KIT_DESIGN 里登记了设计的套件（System 那份是手写的，不在这里）。"""
    rows = []
    for path in sorted(CONDITIONS.glob("告警条件_*.txt")):
        kit = path.name[len(u"告警条件_"):-len(".txt")]
        if kit in bp.KIT_DESIGN:
            rows.append((kit, path))
    return rows


def timing(cond):
    return (cond[u"window"], cond[u"count"], cond[u"recover"])


class DesignInvariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = kit_files()
        assert len(cls.files) == len(bp.KIT_DESIGN), "KIT_DESIGN 里登记的套件和 hub 里的条件文件对不上"

    def test_all_kits_are_covered(self):
        self.assertEqual(sorted(bp.KIT_DESIGN), sorted(kit for kit, _ in self.files))
        self.assertEqual(sorted(list(BUILDERS) + MIGRATED), sorted(bp.KIT_DESIGN))

    def test_every_or_piece_follows_the_design(self):
        for kit, path in self.files:
            pieces = [piece for piece, warnings in alert_pieces.read_pieces(str(path))]
            or_pieces = [piece for piece in pieces if piece[u"operator"] == u"or"]
            self.assertTrue(or_pieces, kit)
            for piece in or_pieces:
                where = u"%s / %s" % (kit, piece[u"name"])
                group = piece[u"name"][len(kit) + 1:]                      # 套件名里可能带连字符，不能按连字符切
                self.assertIn(group, bp.GROUPS, where)                       # 段名 = 套件名-问题类型
                self.assertEqual((piece[u"kit"], piece[u"object_id"]), (kit, piece[u"object_id"]), where)
                self.assertTrue(0 < len(piece[u"name"]) <= 36, where)        # 页面表单的名称上限
                self.assertEqual(piece[u"interval"], bp.INTERVAL, where)     # 告警收敛 60 分钟
                for key in (u"description", u"event_template", u"recover_template", u"suggestion"):
                    self.assertTrue(piece.get(key, u"").strip(), u"%s 缺 %s" % (where, key))
                self.assertTrue(piece[u"suggestion"].strip().startswith(u"1. "), where)
                kinds = set(u"diff" if c[u"comparator"] in (u"diff", u"diff_day") else u"compare" for c in piece[u"conditions"])
                self.assertEqual(len(kinds), 1, u"%s 一段里混了 diff 和按值比较（模板不一样）" % where)
                self.assertEqual(u"metricAverageValue" in piece[u"event_template"], kinds == {u"diff"}, where)
                seen = set()
                for cond in piece[u"conditions"]:
                    metric = cond[u"metric"]
                    for item in cond[u"thresholds"]:
                        self.assertIn(item[u"level"], ALLOWED_LEVELS, u"%s / %s 的等级 %s" % (where, metric, item[u"level"]))
                    self.assertIn(timing(cond), (bp.INSTANT, bp.THRESHOLD, bp.MANUAL), u"%s / %s" % (where, metric))
                    signature = (metric, cond[u"comparator"], json.dumps(cond[u"thresholds"]))
                    self.assertNotIn(signature, seen, u"%s 里 %s 重复" % (where, metric))
                    seen.add(signature)
                    self.assertIn(metric, bp.KIT_DESIGN[kit], u"%s：指标 %s 没在 KIT_DESIGN 里登记（走了自动分组）" % (kit, metric))

    def test_group_timing(self):
        """阈值类组默认 3/3/1；可用性 / 状态 / 日志默认 1/1/1；硬件状态 / 变更默认 1/1/0。偏离默认的必须是在 KIT_DESIGN 里单独指定的。"""
        for kit, path in self.files:
            for piece, _warnings in alert_pieces.read_pieces(str(path)):
                if piece[u"operator"] != u"or":
                    continue
                group = piece[u"name"][len(kit) + 1:]
                default = bp.GROUPS[group][u"timing"]
                for cond in piece[u"conditions"]:
                    spec = bp.KIT_DESIGN[kit][cond[u"metric"]]
                    explicit = (not isinstance(spec, str)) and len(spec) > 3
                    if timing(cond) != default:
                        self.assertTrue(explicit, u"%s / %s：口径 %s 不是组的默认 %s，也没单独登记" % (
                            kit, cond[u"metric"], timing(cond), default))
                if group in (u"资源使用率", u"性能与容量", u"流量突变"):
                    self.assertTrue(all(c[u"comparator"] not in (u"diff", u"diff_day") or group == u"流量突变"
                                        for c in piece[u"conditions"]), kit)

    def test_availability_flags_are_compared_by_value(self):
        """可用性标志（xxx_available / collect_success / alive / reachable）不能再用 diff：一开始就不通反而不报、恢复倒报一条。"""
        for kit, path in self.files:
            for piece, _warnings in alert_pieces.read_pieces(str(path)):
                for cond in piece[u"conditions"]:
                    if any(key in cond[u"metric"] for key in (u"_available", u"_success", u"_alive", u"_complete", u"_reachable")) \
                            and cond[u"metric"] in bp.KIT_DESIGN[kit]:
                        self.assertNotIn(cond[u"comparator"], (u"diff", u"diff_day"), u"%s / %s" % (kit, cond[u"metric"]))

    def test_templates_pass_the_import_tool_check(self):
        for kit, path in self.files:
            for _piece, warnings in alert_pieces.read_pieces(str(path)):
                self.assertEqual(warnings, [], kit)

    def test_every_metric_is_output_by_the_kit(self):
        for kit, path in self.files:
            metrics = bp.kit_metrics(kit)
            self.assertTrue(metrics, u"%s：读不到成品包的 alias_metric.json" % kit)
            for piece, _warnings in alert_pieces.read_pieces(str(path)):
                for cond in piece[u"conditions"]:
                    self.assertIn(cond[u"metric"], metrics, u"%s 的条件引用了套件没有的指标 %s" % (kit, cond[u"metric"]))

    def test_design_table_has_no_stale_entries(self):
        """KIT_DESIGN 里登记的每个指标都要在套件的条件里出现（登记为 None 的除外）。"""
        for kit, path in self.files:
            used = set()
            for piece, _warnings in alert_pieces.read_pieces(str(path)):
                used.update(cond[u"metric"] for cond in piece[u"conditions"])
            extra = set(metric for extra_kit, metric, *_ in bp.EXTRA_CONDITIONS if extra_kit == kit)
            for metric, spec in bp.KIT_DESIGN[kit].items():
                if spec is None:
                    self.assertNotIn(metric, used, u"%s / %s：登记为不再告警，却还在积木里" % (kit, metric))
                else:
                    self.assertTrue(metric in used or metric in extra, u"%s / %s：登记了却没有任何条件用到（过期登记）" % (kit, metric))

    def test_hub_file_equals_shaped_builder_output(self):
        """有构建脚本的 7 个套件：hub 里的积木文件就是构建脚本的条件定义经整形后的结果。"""
        for kit, script in BUILDERS.items():
            path = CONDITIONS / (u"告警条件_%s.txt" % kit)
            self.assertTrue(path.is_file(), kit)
            build = load_module("bp_builder_" + kit, DEVELOPMENT / "scripts" / script)
            if hasattr(build, u"condition_pieces"):                            # 路由器 / 交换机 / 光纤交换机：条件 + 「且」组
                raw = build.condition_pieces()
            else:                                                             # IBM MQ / Oracle / SVC / IPMI：只有一组条件
                raw = [alert_pieces.condition_piece(build.condition_strategy(), kit=kit, kit_version=build.VERSION,
                                                    name=build.PIECE_NAME, source=build.SOURCE)]
            expected = alert_pieces.shape_conditions(raw)
            actual = [piece for piece, _warnings in alert_pieces.read_pieces(str(path))]
            self.assertEqual([(p[u"name"], p[u"conditions"]) for p in actual],
                             [(p[u"name"], p[u"conditions"]) for p in expected], kit)

    def test_hub_file_equals_shaped_source_for_migrated_kits(self):
        """没有构建脚本的 10 个套件：hub 里的积木文件就是迁移脚本读出的旧模板经整形后的结果（旧模板只提供监控什么、阈值多少）。"""
        migrate = load_module("bp_migrate", DEVELOPMENT / "scripts" / "migrate_alert_xlsx_to_pieces.py")
        for kit in migrate.KITS:
            expected, _where, _extra = migrate.expected_pieces(kit)
            path = CONDITIONS / (u"告警条件_%s.txt" % kit[u"kit"])
            actual = [piece for piece, _warnings in alert_pieces.read_pieces(str(path))]
            self.assertEqual([(p[u"name"], p[u"conditions"]) for p in actual],
                             [(p[u"name"], p[u"conditions"]) for p in expected], kit[u"kit"])

    def test_and_pieces_keep_their_conditions_and_get_a_suggestion(self):
        for kit, path in self.files:
            for piece, _warnings in alert_pieces.read_pieces(str(path)):
                if piece[u"operator"] == u"and":
                    self.assertEqual(timing(piece), (1, 1, 0), u"%s / %s" % (kit, piece[u"name"]))
                    self.assertTrue(piece[u"suggestion"].strip(), u"%s / %s 缺处理建议" % (kit, piece[u"name"]))
                    names = [c[u"metric"] for c in piece[u"conditions"]]
                    self.assertEqual(len(set(names)), len(names), piece[u"name"])

    def test_every_piece_has_event_and_recover_templates_and_a_suggestion(self):
        """用户 2026-12-31 要求：事件信息、恢复信息、处理建议都要有——「或」和「且」都一样。"""
        for kit, path in self.files:
            for piece, _warnings in alert_pieces.read_pieces(str(path)):
                for key in (u"event_template", u"recover_template", u"suggestion"):
                    self.assertTrue((piece.get(key) or u"").strip(), u"%s / %s 缺 %s" % (kit, piece[u"name"], key))

    def test_dimensions_in_templates_are_conditional(self):
        """模板里的维度必须单独判断：{% if alertDims|mvalue:'维度' %}（维度名 {{alertDims|mvalue:'维度'|join:','}}）{% endif %}。
        同一段里的指标维度不同（CPU 没有端口维度、端口带宽利用率有），不判断的话没有这个维度的指标会留下一串空格。
        232 上用通知调试实测过（2026-12-31）：判断不成立时整段不显示、不留空格。列出的维度必须是这段里某个指标的关键维度。"""
        guarded = re.compile(u"\\{%\\s*if alertDims\\|mvalue:'([\\w.]+)'\\s*%\\}\\s*（[^{}]+?\\{\\{alertDims\\|mvalue:'\\1'\\|join:','\\}\\}）\\{%\\s*endif\\s*%\\}")
        for kit, path in self.files:
            metrics = bp.kit_metrics(kit)
            for piece, _warnings in alert_pieces.read_pieces(str(path)):
                key_dims = set(dim for c in piece[u"conditions"] for dim in (bp.primary_dim((metrics.get(c[u"metric"]) or {}).get(u"dims")) or []))
                for key in (u"event_template", u"recover_template"):
                    text = piece.get(key) or u""
                    self.assertEqual((text.count(u"%}"), text.count(u"endif") * 2), (text.count(u"{%"), text.count(u"{%")),
                                     u"%s / %s 的 %s：判断块没写全" % (kit, piece[u"name"], key))
                    for dim in guarded.findall(text):
                        self.assertIn(dim, key_dims, u"%s / %s 的 %s 列出了这段指标都没有的维度 %s" % (kit, piece[u"name"], key, dim))
                    left = guarded.sub(u"", text)
                    self.assertNotIn(u"alertDims", left, u"%s / %s 的 %s 里有没加判断的维度" % (kit, piece[u"name"], key))
                    self.assertNotIn(u"{%", left, u"%s / %s 的 %s 里有判断块没写全" % (kit, piece[u"name"], key))

    def test_and_templates_use_display_names_of_their_own_metrics(self):
        """「且」的渲染上下文里只有 metrics（按指标显示名取），写法是 232 上真实告警验证过的
        {{ metrics|mvalue:'显示名'|mvalue:'value' }}：模板里的显示名必须正是这一段条件的指标，文本型指标（实际状态）排在最前；
        解除信息不引用阈值（「且」解除时阈值为空）。"""
        for kit, path in self.files:
            metrics = bp.kit_metrics(kit)
            for piece, _warnings in alert_pieces.read_pieces(str(path)):
                if piece[u"operator"] != u"and":
                    continue
                shown = [metrics[c[u"metric"]][u"displayName"] for c in piece[u"conditions"]]
                for key in (u"event_template", u"recover_template"):
                    got = re.findall(u"metrics\\|mvalue:'([^']+)'\\|mvalue:'value'", piece.get(key) or u"")
                    self.assertEqual(sorted(got), sorted(shown), u"%s / %s 的 %s" % (kit, piece[u"name"], key))
                text_first = [m for m in shown if (metrics[[c[u"metric"] for c in piece[u"conditions"] if metrics[c[u"metric"]][u"displayName"] == m][0]].get(u"dataType") or u"") == u"string"]
                if text_first:
                    self.assertTrue(piece[u"event_template"].startswith(text_first[0] + u" "), piece[u"event_template"])
                self.assertNotIn(u"Threshold", piece[u"recover_template"], piece[u"name"])

    def test_old_single_group_names_are_gone(self):
        for kit, path in self.files:
            names = [piece[u"name"] for piece, _warnings in alert_pieces.read_pieces(str(path))]
            for name in names:
                self.assertFalse(name.endswith(u"-常规阈值") or name.endswith(u"-实例通用告警"), name)

    def test_shaping_is_deterministic_and_round_trips_through_text(self):
        for kit, path in self.files:
            pieces = [piece for piece, _warnings in alert_pieces.read_pieces(str(path))]
            again = alert_pieces.shape_conditions(pieces)
            self.assertEqual([(p[u"name"], p[u"conditions"], p[u"suggestion"]) for p in pieces],
                             [(p[u"name"], p[u"conditions"], p[u"suggestion"]) for p in again], kit)


class RulePieces(unittest.TestCase):
    """规则积木（rules/）：每个有套件级告警条件的模型一段，把这个模型下各套件的条件和告警丰富组合成一条规则。
    由 alert_best_practice.py 的 write-rules 生成，不手改；手写的「主机基础资源告警」不受影响。"""

    @classmethod
    def setUpClass(cls):
        cls.design = bp.rule_design()                      # [(按现有积木生成的规则积木, 文件头说明行)]
        cls.pieces = {}                                     # 名称 → 积木，hub 里除规则以外的全部积木
        cls.by_kind = {}                                   # (内部类型, 是否套件级) → [积木]
        for path in alert_pieces.iter_files(str(HUB / "alert-policy")):
            for piece, _warnings in alert_pieces.read_pieces(str(path)):
                if piece[u"kind"] != u"rule":
                    cls.pieces[piece[u"name"]] = piece
                    cls.by_kind.setdefault((piece[u"kind"], piece.get(u"type")), []).append(piece)
        cls.rules = {}                                      # 规则名 → 规则积木（从 hub 的规则文件读回）
        for path in sorted((HUB / "alert-policy" / "rules").glob(u"告警规则_*.txt")):
            for piece, _warnings in alert_pieces.read_pieces(str(path)):
                cls.rules[piece[u"name"]] = piece

    def test_every_model_with_kit_conditions_has_exactly_one_generated_rule(self):
        models = set(p[u"object_id"] for p in self.pieces.values() if p[u"kind"] == u"condition" and p.get(u"kit"))
        self.assertEqual(sorted(bp.RULE_NAMES), sorted(models))
        self.assertEqual(sorted(bp.RULE_NAMES.values()), sorted(rule[u"name"] for rule in self.rules.values() if rule[u"name"] in bp.RULE_NAMES.values()))
        self.assertIn(u"主机基础资源告警", self.rules)                      # 手写的规则积木还在
        self.assertEqual(len(self.rules), len(bp.RULE_NAMES) + 1)

    def test_references_resolve_to_pieces_of_the_same_model(self):
        for rule in self.rules.values():
            for key, kind, typ in ((u"conditions", u"condition", None), (u"enrich", u"fill", u"resource"), (u"targets", u"target", None), (u"notifies", u"notify", None)):
                for name in rule.get(key) or []:
                    piece = self.pieces.get(name)
                    self.assertIsNotNone(piece, u"%s 引用的 %s「%s」在 hub 里找不到" % (rule[u"name"], key, name))
                    self.assertEqual((piece[u"kind"], piece.get(u"type") if typ else None), (kind, typ),
                                     u"%s 的 %s 引用的「%s」不是这一类积木" % (rule[u"name"], key, name))
                    self.assertEqual(piece[u"object_id"], rule[u"object_id"], u"%s 引用了别的模型的积木「%s」" % (rule[u"name"], name))

    def test_every_condition_piece_is_bound_by_exactly_one_rule(self):
        """每段告警条件恰好挂在一条规则上：套件级的挂在生成的规则里，手写的模型级条件（System 三组）只挂在手写的主机基础资源告警上。"""
        counts = Counter(name for rule in self.rules.values() for name in rule[u"conditions"])
        for piece in self.by_kind.get((u"condition", u"condition"), []):
            name = piece[u"name"]
            self.assertEqual(counts.get(name, 0), 1, u"%s 被 %d 条规则引用" % (name, counts.get(name, 0)))
        self.assertEqual(sorted(self.rules[u"主机基础资源告警"][u"conditions"]), sorted(u"System-%s" % x for x in (u"CPU使用率", u"内存使用率", u"文件系统使用率")))
        for name in self.rules[u"主机基础资源告警"][u"conditions"]:
            self.assertNotIn(name, self.rules[u"主机套件监控告警"][u"conditions"], name)

    def test_generated_rules_are_disabled_with_the_standard_priority(self):
        for rule in self.rules.values():
            self.assertEqual(rule[u"priority"], bp.RULE_PRIORITY, rule[u"name"])
            if rule[u"name"] in bp.RULE_NAMES.values():
                self.assertFalse(rule[u"enabled"], u"%s 生成的规则不该默认启用" % rule[u"name"])

    def test_rule_names_are_unique_and_short_enough(self):
        names = [rule[u"name"] for rule in self.rules.values()]
        self.assertEqual(len(set(names)), len(names))
        for name in names:
            self.assertTrue(len(name) <= 36, name)

    def test_every_resource_piece_is_used_by_a_rule_of_its_model(self):
        """模型级的告警丰富可以被同一个模型的多条规则共用（主机的两条规则都带「主机-操作系统与所属系统」），所以只要求「被自己模型的规则用到"""
        for piece in self.by_kind.get((u"fill", u"resource"), []):
            name = piece[u"name"]
            used = [rule for rule in self.rules.values() if name in (rule.get(u"enrich") or [])]
            self.assertTrue(used, u"%s 没有被任何规则引用" % name)
            self.assertTrue(all(rule[u"object_id"] == piece[u"object_id"] for rule in used), name)

    def test_generated_files_equal_the_design_and_pass_the_import_tool_check(self):
        self.assertEqual(sorted(piece[u"name"] for piece, _notes in self.design), sorted(bp.RULE_NAMES.values()))
        for piece, notes in self.design:
            path = alert_pieces.piece_path(u"rule", piece[u"name"])
            self.assertEqual(io.open(str(path), encoding="utf-8").read(), alert_pieces.render_file([piece], notes), piece[u"name"])
        for path in sorted((HUB / "alert-policy" / "rules").glob(u"告警规则_*.txt")):
            for _piece, warnings in alert_pieces.read_pieces(str(path)):
                self.assertEqual(warnings, [], path.name)


class EnrichPieces(unittest.TestCase):
    def test_enrich_files_match_the_design(self):
        self.assertEqual(bp.write_enrich(check_only=True), 0)
        for model_id, (name, fields) in bp.ENRICH_DESIGN.items():
            path = ENRICH / (u"资源信息丰富_%s.txt" % model_id)
            rows = alert_pieces.read_pieces(str(path))
            self.assertEqual([warnings for _piece, warnings in rows], [[]], model_id)
            pieces = [piece for piece, _warnings in rows]
            self.assertEqual(len(pieces), 1, model_id)
            piece = pieces[0]
            self.assertEqual((piece[u"kind"], piece[u"type"], piece[u"name"], piece[u"object_id"]), (u"fill", u"resource", name, model_id))
            self.assertEqual([(f[u"id"], f[u"path"], f[u"label"]) for f in piece[u"fields"]], [tuple(f) for f in fields], model_id)

    def test_field_ids_are_unique_per_model(self):
        for model_id, (name, fields) in bp.ENRICH_DESIGN.items():
            ids = [f[0] for f in fields]
            self.assertEqual(len(set(ids)), len(ids), model_id)
            self.assertTrue(all(len(i) <= 36 and i for i in ids), model_id)

    def test_device_models_carry_room_rack_and_u_position(self):
        for model_id in (u"SWITCH@ONEMODEL", u"ROUTER@ONEMODEL", u"FIBERCHANNEL_SWITCH@ONEMODEL", u"PHYSICAL_SERVER@ONEMODEL",
                         u"STORAGE@ONEMODEL", u"LOADBALANCER@ONEMODEL"):
            paths = [f[1] for f in bp.ENRICH_DESIGN[model_id][1]]
            self.assertEqual(paths, [u"rack.idc.name", u"rack.name", u"startU", u"occupiedU"], model_id)

    def test_deployment_instance_models_reach_the_system_through_the_host(self):
        for model_id in (u"IBMMQ@ONEMODEL", u"ORACLE@ONEMODEL", u"BCS@ONEMODEL", u"BWS@ONEMODEL"):
            self.assertIn((u"systemName", u"host.serviceSets.system.name", u"所属系统"), [tuple(f) for f in bp.ENRICH_DESIGN[model_id][1]])

    def test_model_names_are_unique_across_pieces(self):
        """平台按「模型 + 名称」查重：资源信息丰富与条件积木在同一个模型下不能重名。"""
        problems, _warnings = alert_pieces.check(list(alert_pieces.iter_files(ENRICH)) + list(alert_pieces.iter_files(CONDITIONS)))
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
