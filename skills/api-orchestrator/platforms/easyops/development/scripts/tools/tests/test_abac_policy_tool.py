# -*- coding: utf-8 -*-
"""ABAC 权限策略工具离线回归：规格校验、规则展开、过滤条件、Excel 往返、影响提示、命令行。

不访问网络。权限点目录用源码内置的默认动作（permission_service/internal/org/config.go:455-820）
在测试里合成；Excel 的格式基准是一份平台真实导出（fixtures/abac_policy_platform_export/，
2026-12-23 取自 192.168.110.24 的 instance_excel.export）。

运行:
  cd skills/api-orchestrator/platforms/easyops/development/scripts/tools
  python3 -B -m unittest tests.test_abac_policy_tool
"""
import argparse
import contextlib
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import OrderedDict
from pathlib import Path

EASYOPS = Path(__file__).resolve().parents[4]
SOURCE = EASYOPS / 'development' / 'scripts' / 'tools' / 'abac_policy_tool.py'
FIXTURE_DIR = Path(__file__).resolve().parent / 'fixtures' / 'abac_policy_platform_export'
GOLDEN_EXPORT = FIXTURE_DIR / 'platform_export_permission_policy_20261223.xlsx'
HUB_SOURCE = EASYOPS / 'hub' / 'scripts' / 'EasyOps开发脚本合集' / 'tools' / 'abac_policy_tool.py'

SPEC = importlib.util.spec_from_file_location('abac_policy_tool', str(SOURCE))
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

CMDB_INSTANCE, CMDB_MODEL, PERMISSION_POLICY = 'CMDB:instance', 'CMDB:model', 'PERMISSION:policy'
POLICY_OBJECT = 'PERMISSION_POLICY@ONEMODEL'


def dyn(key):
    return '{"type": "dynamicDefault", "filterKey": "%s", "source": "cmdbInheritAuthorizer"}' % key


DYNAMIC_READ = dyn('readAuthorizers')

# (动作 id, 动作点类型, 权限点资源, 资源类型, 所属模块, 默认规则或 None)
DEFAULT_ACTIONS = [
    ('cmdb:instance:create', 'Write', '*', 'cmdbObject', CMDB_INSTANCE, {'effect': 'allow', 'filters': '[{}]'}),
    ('cmdb:instance:access', 'Read', '*', 'cmdbInstance', CMDB_INSTANCE, {'effect': 'allow', 'filters': DYNAMIC_READ}),
    ('cmdb:instance:list', 'List', '*', 'cmdbInstance', CMDB_INSTANCE, {'effect': 'allow', 'filters': DYNAMIC_READ}),
    ('cmdb:instance:update', 'Write', '*', 'cmdbInstance', CMDB_INSTANCE, {'effect': 'allow', 'filters': dyn('updateAuthorizers')}),
    ('cmdb:instance:delete', 'Write', '*', 'cmdbInstance', CMDB_INSTANCE, {'effect': 'allow', 'filters': dyn('deleteAuthorizers')}),
    ('cmdb:instance:operate', 'Read', '*', 'cmdbInstance', CMDB_INSTANCE, {'effect': 'allow', 'filters': dyn('operateAuthorizers')}),
    ('cmdb:instance:export', 'Read', '*', 'cmdbObject', CMDB_INSTANCE, {'effect': 'allow', 'filters': '[{}]'}),
    ('cmdb:instance:apply', 'Read', '*', 'cmdbInstance', CMDB_INSTANCE, {'effect': 'allow', 'filters': DYNAMIC_READ}),
    ('cmdb:object:create', 'Write', '*', 'cmdbObject', CMDB_MODEL, None),
    ('cmdb:object:access', 'Read', '*', 'cmdbObject', CMDB_MODEL,
     {'effect': 'allow', 'filters': '[{"readAuthorizers": {"$exists": false}},{"readAuthorizers": {"$in": {{.Session.Identity}} }}]'}),
    ('permission:policy:create', 'Write', POLICY_OBJECT, 'cmdbObject', PERMISSION_POLICY, None),
    ('permission:policy:access', 'Read', POLICY_OBJECT, 'cmdbInstance', PERMISSION_POLICY, None),
    ('permission:policy:list', 'List', POLICY_OBJECT, 'cmdbInstance', PERMISSION_POLICY, None),
    ('permission:access_user', 'Read', 'USER', 'cmdbInstance', 'USER:user', {'effect': 'allow', 'filters': '[{}]'}),
    ('permission:update_user', 'Write', 'USER', 'cmdbInstance', 'USER:user', None),
    ('permission:delete_user', 'Write', 'USER', 'cmdbInstance', 'USER:user', None),
    ('permission:access_user_group', 'Read', 'USER_GROUP', 'cmdbInstance', 'USER:user', {'effect': 'allow', 'filters': '[{}]'}),
    ('permission:update_user_group', 'Write', 'USER_GROUP', 'cmdbInstance', 'USER:user', None),
    ('permission:delete_user_group', 'Write', 'USER_GROUP', 'cmdbInstance', 'USER:user', None),
]
ALL_LETTERS = 'ABCDEFGHIJKLMNOPQRSTU'


def catalog_rows():
    rows = []
    for aid, level, resource, rtype, module, default in DEFAULT_ACTIONS:
        rows.append(OrderedDict([
            ('id', aid), ('accessLevel', level), ('resource', resource), ('resourceType', rtype),
            ('isDefaultPolicy', default is not None), ('defaultPolicy', default), ('memo', '权限点 ' + aid),
            ('disable', False),
            ('system_module', [OrderedDict([('id', module), ('name', module), ('instanceId', '6536d8f84ca8d')])]),
        ]))
    return rows


GROUPS = [OrderedDict([('instanceId', '65eb84fe485ed'), ('name', '服务保障科')]),
          OrderedDict([('instanceId', '65c8273cd37c1'), ('name', '巡检组')])]
ROLES = [OrderedDict([('instanceId', '6536d8f81e651'), ('role', '主机管理人员')]),
         OrderedDict([('instanceId', '6536d8f81de81'), ('role', '系统管理员')])]


def make_ctx(catalog=True, groups=True, roles=True, existing=(), allow_overwrite=False):
    return {
        'catalog': OrderedDict((r['id'], r) for r in catalog_rows()) if catalog else OrderedDict(),
        'groups': OrderedDict((g['name'], g['instanceId']) for g in GROUPS) if groups else None,
        'roles': OrderedDict((r['role'], r['instanceId']) for r in ROLES) if roles else None,
        'existing': set(existing),
        'allow_overwrite': allow_overwrite,
    }


def policy(name='p1', **kwargs):
    body = OrderedDict([('name', name), ('effect', 'allow'),
                        ('statements', [{'resource': 'HOST', 'level': 'read_only'}])])
    body.update(kwargs)
    return body


def build(policies, **ctx_kwargs):
    return tool.build_from_spec({'policies': policies}, make_ctx(**ctx_kwargs))


def make_tmp(prefix):
    base = EASYOPS / '.local'
    base.mkdir(exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(base)))


def snapshot(path):
    """Excel 的可比形态。cells 只收有值的格子；visible 不收被合并遮住的格子（它们不参与显示）。"""
    import openpyxl
    ws = openpyxl.load_workbook(path).worksheets[0]
    hidden = set()
    merges = []
    for mr in ws.merged_cells.ranges:
        merges.append('%s:%s' % (mr.coord.split(':')[0], mr.coord.split(':')[-1]))
        for row in ws.iter_rows(min_row=mr.min_row, max_row=mr.max_row, min_col=mr.min_col, max_col=mr.max_col):
            for cell in row:
                if (cell.row, cell.column) != (mr.min_row, mr.min_col):
                    hidden.add(cell.coordinate)
    cells, visible = OrderedDict(), OrderedDict()
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is not None and cell.value != '':
                cells[cell.coordinate] = cell.value
            if cell.coordinate in hidden:
                continue
            visible[cell.coordinate] = (cell.fill.fgColor.rgb if cell.fill.fill_type else None,
                                        cell.border.left.style is not None, cell.font.sz, cell.alignment.horizontal)
    dvs = sorted('%s|%s|blank=%s' % (str(dv.sqref), dv.formula1, dv.allow_blank)
                 for dv in ws.data_validations.dataValidation)
    widths = {key: value.width for key, value in ws.column_dimensions.items()}
    return {'cells': cells, 'visible': visible, 'merges': sorted(merges), 'dvs': dvs, 'widths': widths,
            'sheet': ws.title, 'size': (ws.max_row, ws.max_column)}


def filled_coords(state):
    return {coord for coord, style in state['visible'].items() if style[0] == 'FFDBEEF4'}


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = make_tmp('test-abac-policy-')

    def tearDown(self):
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def run_tool(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tool.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def write_json(self, name, obj):
        path = self.tmp / name
        path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding='utf-8')
        return str(path)

    def write_ndjson(self, name, rows):
        path = self.tmp / name
        path.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')
        return str(path)

    def file_names(self):
        return sorted(p.name for p in self.tmp.iterdir())


class GoldenExportTests(TmpCase):
    """格式基准：平台真实导出的策略 Excel。"""

    def test_parse_reads_platform_export(self):
        instances = tool.parse_export_xlsx(str(GOLDEN_EXPORT))
        self.assertEqual(len(instances), 1)
        inst = instances[0]
        self.assertEqual(inst['name'], '策略管理默认策略')
        self.assertEqual((inst['policyType'], inst['effect'], inst['memo']), ('system', 'allow', '策略管理'))
        self.assertEqual((inst['allUser'], inst['disable'], inst['editMode']), ('false', 'false', 'normal'))
        self.assertEqual(inst['role'], ['系统管理员'])
        self.assertEqual(inst['user_group'], [])
        statements = inst['statement']
        self.assertEqual([s['action'] for s in statements], [
            'permission:policy:create', 'permission:policy:access', 'permission:policy:list',
            'permission:policy:update', 'permission:policy:delete'])
        self.assertEqual(statements[0]['resourceType'], 'cmdbObject')
        self.assertEqual([s['resourceType'] for s in statements[1:]], ['cmdbInstance'] * 4)
        for statement in statements:
            self.assertEqual(statement['resource'], POLICY_OBJECT)
            self.assertEqual(statement['filters'], '[{}]')
            self.assertEqual(statement['extraRelationPath'], '[]')
            self.assertEqual(statement['systemModule'], 'PERMISSION:policy')
        self.assertNotIn('extraFilterType', statements[0], '平台导出里该列为空，回读应省略')
        self.assertNotIn('columnDBSearchPrepare', inst)

    def test_headers_match_builtin_columns(self):
        headers = tool.headers_of_xlsx(str(GOLDEN_EXPORT))
        expected_top = []
        for col in tool.COLUMNS:
            expected_top.extend([col.header] + [''] * (col.width - 1))
        self.assertEqual([h[0] for h in headers], list(range(1, 22)))
        self.assertEqual([h[1] for h in headers], expected_top)
        self.assertEqual([h[2] for h in headers if h[2]],
                         [sub[1] for col in tool.COLUMNS if col.sub for sub in col.sub])

    def test_rewrite_is_identical_to_platform_export(self):
        instances = tool.parse_export_xlsx(str(GOLDEN_EXPORT))
        for inst in instances:
            inst['_role_names'] = list(inst['role'])
            inst['_group_names'] = list(inst['user_group'])
        out = str(self.tmp / 'rewrite.xlsx')
        self.assertEqual(tool.write_export_xlsx(out, instances), 5)
        golden, mine = snapshot(str(GOLDEN_EXPORT)), snapshot(out)
        for key in ('sheet', 'size', 'cells', 'merges', 'dvs', 'widths', 'visible'):
            self.assertEqual(mine[key], golden[key], key)
        self.assertEqual(len(golden['cells']), 68)
        self.assertEqual(len(golden['merges']), 22)
        self.assertEqual(len(golden['dvs']), 5)
        self.assertEqual(len(golden['visible']), 86)
        self.assertEqual(filled_coords(golden), {c for c in golden['visible'] if int(c[1:]) in (1, 2)})
        self.assertEqual(len(filled_coords(golden)), 25)
        self.assertEqual(filled_coords(mine), filled_coords(golden))
        self.assertEqual(self.file_names(), ['rewrite.xlsx'], '临时文件须清理')


class HubCopyTests(unittest.TestCase):
    def test_hub_copy_matches_development_source(self):
        """Hub 里的成品副本必须与开发目录的源码逐字节一致（改源码在 development 改，再同步过去）。"""
        self.assertTrue(HUB_SOURCE.is_file(), 'Hub 里应有工具源码的成品副本：%s' % HUB_SOURCE)
        self.assertEqual(HUB_SOURCE.read_bytes(), SOURCE.read_bytes(), 'Hub 副本与开发源码不一致，改完源码要同步 Hub')


class FiltersTests(unittest.TestCase):
    def test_empty_forms_become_match_all(self):
        for value in (None, '', '   ', [], {}, [{}], [OrderedDict()]):
            self.assertEqual(tool.normalize_filters(value), ('[{}]', 'all', None), repr(value))

    def test_object_and_array_are_compacted(self):
        self.assertEqual(tool.normalize_filters({'osSystem': 'Windows'}),
                         ('[{"osSystem":"Windows"}]', 'yaml', None))
        self.assertEqual(tool.normalize_filters([{'a': 1}, {'b': [1, 2]}]),
                         ('[{"a":1},{"b":[1,2]}]', 'yaml', None))

    def test_single_object_string_is_normalized_to_array(self):
        """平台运行时只按对象数组反序列化 filters，单个对象的写法能存进去、生效时会失败。"""
        self.assertEqual(tool.normalize_filters('{"osSystem":"Windows"}'), ('[{"osSystem":"Windows"}]', 'yaml', None))
        self.assertEqual(tool.normalize_filters(' {"a":{"$in":{{.Session.Identity}}}} '),
                         ('[{"a":{"$in":{{.Session.Identity}}}}]', 'yaml', None))
        self.assertEqual(tool.normalize_filters('{}'), ('[{}]', 'all', None))
        instances, report = build([policy(allUser=True, statements=[
            OrderedDict([('resource', 'HOST'), ('actions', ['cmdb:instance:list']), ('filters', {'osSystem': 'Windows'})])])])
        self.assertEqual(report.of('E'), [])
        self.assertEqual(instances[0]['statement'][0]['filters'], '[{"osSystem":"Windows"}]')

    def test_string_kept_verbatim(self):
        text = '[{"$or":[{"owner.name":"{{.Session.User}}"}]}]'
        self.assertEqual(tool.normalize_filters('  ' + text + '  '), (text, 'yaml', None))

    def test_identity_placeholder_with_or_without_quotes(self):
        text = '[{"owner.name":{"$in":{{.Session.Identity}}}}]'
        self.assertEqual(tool.normalize_filters(text), (text, 'yaml', None))
        quoted = '[{"owner.name":{"$in":"{{.Session.Identity}}"}}]'
        self.assertEqual(tool.normalize_filters(quoted), (quoted, 'yaml', None))

    def test_prepare_placeholder_with_or_without_quotes(self):
        self.assertEqual(tool.normalize_filters('[{"operator":"{{.Prepare.creator}}"}]')[2], None)
        self.assertEqual(tool.normalize_filters('[{"operator":{{.Prepare.creator}}}]')[2], None)

    def test_invalid_filters_are_rejected(self):
        for bad in ('not json [', '[1, 2]', '"plain"', '{"a":{{.Session.Department}}}',
                    '[{"a":"{{ .Session.User }}"}]', '[{"a":{{}}}]', '[["x"]]', '42'):
            _, _, err = tool.normalize_filters(bad)
            self.assertTrue(err, bad)
        self.assertIn('未知占位符', tool.normalize_filters('{"a":{{.Session.Department}}}')[2])
        self.assertIn('不是合法 JSON', tool.normalize_filters('not json [')[2])
        self.assertIn('第 1 项不是条件对象', tool.normalize_filters('[1, 2]')[2])
        self.assertIn('顶层必须是条件对象数组', tool.normalize_filters('"plain"')[2])

    def test_describe_default(self):
        self.assertEqual(tool.describe_default({'effect': 'allow', 'filters': '[{}]'}), '允许所有人')
        self.assertEqual(tool.describe_default({'effect': 'allow', 'filters': ' ' + DYNAMIC_READ + ' '}),
                         '允许：按实例的白名单字段 readAuthorizers（dynamicDefault）')
        self.assertEqual(tool.describe_default({'effect': 'allow', 'filters': '[{"readAuthorizers": {"$exists": false}}]'}),
                         '允许：按白名单字段 readAuthorizers')
        self.assertEqual(tool.describe_default({'effect': 'deny', 'filters': '[{"a":1}]'}), '拒绝：按白名单字段 a')
        self.assertEqual(tool.describe_default({'effect': 'allow', 'filters': '[{"a":{"$in":[1]}}]'}),
                         '允许：按白名单字段 a')
        self.assertEqual(tool.describe_default({'effect': 'allow', 'filters': '[{}]'}), '允许所有人')
        self.assertEqual(tool.describe_default({'effect': 'allow', 'filters': '{bad'}), '允许：{bad')
        self.assertIsNone(tool.describe_default(None))
        self.assertIsNone(tool.describe_default({'filters': '[{}]'}), '没有 effect 不算默认规则')


class ExpandTests(unittest.TestCase):
    def test_level_expands_to_sorted_statements_with_catalog_fields(self):
        instances, report = build([policy()])
        self.assertEqual(report.of('E'), [])
        statements = instances[0]['statement']
        self.assertEqual([s['action'] for s in statements], [
            'cmdb:instance:access', 'cmdb:instance:apply', 'cmdb:instance:list',
            'cmdb:instance:operate', 'cmdb:instance:export'])
        self.assertEqual(statements[0], OrderedDict([
            ('action', 'cmdb:instance:access'), ('resourceType', 'cmdbInstance'), ('resource', 'HOST'),
            ('filters', '[{}]'), ('accessLevel', 'Read'), ('systemModule', 'CMDB:instance'),
            ('extraFilterType', 'all'), ('extraRelationPath', [])]))
        self.assertEqual((statements[-1]['resourceType'], statements[-1]['accessLevel']), ('cmdbObject', 'Read'),
                         '导出是模型级动作，按 资源类型+资源+动作 排序后落在最后')

    def test_bundles_match_platform_templates(self):
        base = {'cmdb:instance:access', 'cmdb:instance:apply', 'cmdb:instance:operate', 'cmdb:instance:list'}
        self.assertEqual(set(tool.BUNDLES['read_only']), base | {'cmdb:instance:export'})
        self.assertEqual(set(tool.BUNDLES['operate']), base | {'cmdb:instance:update', 'cmdb:instance:delete'})
        self.assertEqual(set(tool.BUNDLES['all']),
                         base | {'cmdb:instance:export', 'cmdb:instance:update', 'cmdb:instance:delete',
                                 'cmdb:instance:create'})
        self.assertEqual([len(v) for v in tool.BUNDLES.values()], [5, 6, 8])
        for aids in tool.BUNDLES.values():
            self.assertEqual(len(aids), len(set(aids)))

    def test_actions_union_and_custom_filters(self):
        instances, _ = build([policy(statements=[OrderedDict([
            ('resource', 'HOST'), ('level', 'operate'),
            ('actions', ['cmdb:instance:export', 'cmdb:instance:update']),
            ('filters', [{'osSystem': 'Windows'}])])])])
        actions = [s['action'] for s in instances[0]['statement']]
        self.assertEqual(actions.count('cmdb:instance:update'), 1)
        self.assertEqual(len(actions), 7)
        self.assertTrue(all(s['filters'] == '[{"osSystem":"Windows"}]' and s['extraFilterType'] == 'yaml'
                            for s in instances[0]['statement']))

    def test_instance_defaults(self):
        instances, _ = build([policy(memo='m')])
        inst = tool.strip_helpers(instances)[0]
        self.assertEqual(list(inst.keys()), ['name', 'policyType', 'effect', 'memo', 'allUser', 'disable',
                                             'editMode', 'statement'])
        self.assertEqual((inst['policyType'], inst['effect'], inst['memo'], inst['allUser'], inst['disable'],
                          inst['editMode']), ('custom', 'allow', 'm', False, False, 'normal'))
        self.assertEqual(instances[0]['_role_names'], [])
        self.assertEqual(instances[0]['_group_names'], [])

    def test_fixed_resource_action_filled_from_catalog(self):
        instances, report = build([policy(statements=[{'actions': ['permission:policy:list'], 'filters': '[{}]'}])])
        self.assertEqual(report.of('E'), [])
        statement = instances[0]['statement'][0]
        self.assertEqual((statement['resource'], statement['systemModule'], statement['resourceType'],
                          statement['accessLevel']), (POLICY_OBJECT, 'PERMISSION:policy', 'cmdbInstance', 'List'))

    def test_rule_errors(self):
        cases = [
            ([{'actions': ['cmdb:instance:create']}], '必须写明 resource'),
            ([{'resource': 'HOST', 'actions': ['permission:policy:create']}], '只作用于资源「%s」' % POLICY_OBJECT),
            ([{'resource': 'HOST', 'actions': ['cmdb:instance:nope']}], '不在权限点目录里'),
            ([{'resource': 'HOST', 'systemModule': 'CMDB:model', 'actions': ['cmdb:instance:access']}],
             '规格写的是「CMDB:model」'),
            ([{'resource': 'HOST', 'actions': ['cmdb:instance:access'], 'filters': 'oops'}], '不是合法 JSON'),
            ([{'resource': 'HOST', 'level': 'admin'}], 'level「admin」不存在，可选 read_only / operate / all'),
            ([{'resource': 'HOST'}], '既没有 level 也没有 actions'),
            (['x'], '不是对象'),
        ]
        for statements, expected in cases:
            instances, report = build([policy(statements=statements)])
            self.assertEqual(instances, [], expected)
            self.assertTrue(any(expected in msg for msg in report.of('E')), (expected, report.of('E')))

    def test_invalid_level_reports_a_single_error(self):
        _, report = build([policy(statements=[{'resource': 'HOST', 'level': 'admin'}])])
        self.assertEqual(report.of('E'), ['策略「p1」 规则#1：level「admin」不存在，可选 read_only / operate / all'])

    def test_policy_level_errors(self):
        bad = [
            ([policy(effect='allow_all')], 'effect 必须是 allow 或 deny，实际是 \'allow_all\''),
            ([policy(editMode='code')], 'editMode 只能是 normal 或 highLevel'),
            ([policy(statements=[])], 'statements 必须是非空数组'),
            ([policy(statements='x')], 'statements 必须是非空数组'),
            ([OrderedDict([('name', ' '), ('effect', 'allow'), ('statements', [{'resource': 'HOST'}])])], 'name 必填'),
            ([OrderedDict([('effect', 'allow'), ('statements', [{'resource': 'HOST'}])])], 'name 必填'),
            ([policy(columnDBSearchPrepare={'name': 'n'})], 'columnDBSearchPrepare.resource 必填'),
            ([policy(columnDBSearchPrepare={'name': 'n', 'resource': 'r', 'filter': 'bad', 'fields': ['a']})],
             'columnDBSearchPrepare.filter 不是合法 JSON'),
            ([policy(columnDBSearchPrepare={'name': 'n', 'resource': 'r', 'filter': '[{}]', 'fields': []})],
             'columnDBSearchPrepare.fields 必须是非空数组'),
            ([policy(columnDBSearchPrepare='x')], 'columnDBSearchPrepare 必须是对象'),
            ([policy(name='dup'), policy(name='dup')], '出现了两次'),
        ]
        for policies, expected in bad:
            instances, report = build(policies)
            self.assertEqual(instances, [], expected)
            self.assertTrue(any(expected in msg for msg in report.of('E')), (expected, report.of('E')))
        self.assertEqual(build([])[1].of('E'), ['规格文件里没有 policies（需要是非空数组）'])
        self.assertEqual(build('x')[1].of('E'), ['规格文件里没有 policies（需要是非空数组）'])
        self.assertEqual(tool.build_from_spec([], make_ctx())[1].of('E'), ['规格文件里没有 policies（需要是非空数组）'])

    def test_column_prepare_is_validated_and_kept(self):
        prepare = OrderedDict([('name', 'n'), ('resource', 'USER'), ('filter', '[{"name":"{{.Session.User}}"}]'),
                               ('fields', ['instanceId'])])
        instances, report = build([policy(statements=[{'resource': 'HOST', 'actions': ['cmdb:instance:access'],
                                                      'filters': '[{}]'}], columnDBSearchPrepare=prepare)])
        self.assertEqual(report.of('E'), [])
        self.assertEqual(tool.strip_helpers(instances)[0]['columnDBSearchPrepare'], prepare)

    def test_extra_relation_path_is_kept(self):
        path = [{'objectId': 'SERVICE_SET@ONEMODEL', 'relationSideId': 'serviceSets'}]
        instances, _ = build([policy(allUser=True, statements=[{'resource': 'HOST', 'actions': ['cmdb:instance:list'],
                                                               'extraRelationPath': path}])])
        self.assertEqual(instances[0]['statement'][0]['extraRelationPath'], path)


class BindingTests(TmpCase):
    def test_names_resolve_to_instance_ids(self):
        instances, report = build([policy(allUser=False, user_groups=['服务保障科', '巡检组', '服务保障科'],
                                          roles=['主机管理人员'])])
        self.assertEqual(report.of('E'), [])
        inst = tool.strip_helpers(instances)[0]
        self.assertEqual(inst['user_group'], ['65eb84fe485ed', '65c8273cd37c1'])
        self.assertEqual(inst['role'], ['6536d8f81e651'])
        self.assertFalse(any('不会对任何人生效' in m for m in report.of('W')))

    def test_unknown_subject_is_an_error_only_when_catalog_given(self):
        spec = [policy(user_groups=['不存在的组'], roles=['不存在的角色'])]
        _, report = build(spec)
        self.assertTrue(any('用户组「不存在的组」在现网用户组列表里找不到' in m for m in report.of('E')))
        self.assertTrue(any('角色「不存在的角色」在现网角色列表里找不到' in m for m in report.of('E')))
        instances, report = build(spec, groups=False, roles=False)
        self.assertEqual(report.of('E'), [])
        clean = tool.strip_helpers(instances)[0]
        self.assertNotIn('user_group', clean)
        self.assertNotIn('role', clean)
        self.assertTrue(any('未提供用户组列表' in m for m in report.of('W')))
        self.assertTrue(any('未提供角色列表' in m for m in report.of('W')))
        self.assertEqual(instances[0]['_group_names'], ['不存在的组'], 'Excel 关系列仍按名称填写')
        self.assertEqual(instances[0]['_role_names'], ['不存在的角色'])

    def test_policy_without_subject_is_warned(self):
        _, report = build([policy()])
        self.assertEqual(report.of('E'), [])
        self.assertTrue(any('不会对任何人生效' in m for m in report.of('W')))

    def test_existing_name_collision(self):
        _, report = build([policy(name='old')], existing=['old'])
        self.assertTrue(any('与现网已有策略同名' in m for m in report.of('E')))
        _, report = build([policy(name='old')], existing=['old'], allow_overwrite=True)
        self.assertEqual(report.of('E'), [])
        self.assertTrue(any('导入会覆盖对方' in m for m in report.of('W')))

    def test_duplicate_name_in_binding_file_is_rejected(self):
        path = self.write_ndjson('groups.ndjson',
                                 GROUPS + [OrderedDict([('instanceId', '65c8273cd37c2'), ('name', '服务保障科')])])
        code, out, err = self.run_tool('check', '--spec', self.write_json('s.json', {'policies': [policy()]}),
                                       '--groups', path)
        self.assertEqual(code, tool.EXIT_ERROR)
        self.assertIn('对应多个实例', err)
        self.assertIn('[load_bindings]', err)
        self.assertIn('Traceback', err)


class ImpactTests(unittest.TestCase):
    def test_impact_groups_by_resource_and_action(self):
        _, report = build([
            policy('只读', user_groups=['服务保障科'],
                   statements=[{'resource': 'SWITCH@ONEMODEL', 'level': 'read_only'}]),
            policy('禁删', effect='deny', allUser=True,
                   statements=[{'resource': 'HOST', 'actions': ['cmdb:instance:delete'],
                                'filters': [{'osSystem': 'Windows'}]}]),
        ])
        infos = report.of('I')
        self.assertEqual(infos[0], '资源 HOST（1 个动作改由策略判定）：')
        host_lines = [msg.strip() for msg in infos[1:2]]
        self.assertEqual(host_lines, [
            'cmdb:instance:delete ← 「禁删」拒绝→所有用户　｜原默认规则：允许：按实例的白名单字段 deleteAuthorizers'
            '（dynamicDefault）（不再生效）　｜未覆盖所有用户'])
        self.assertEqual(infos[2], '资源 SWITCH@ONEMODEL（5 个动作改由策略判定）：')
        switch_lines = [msg.strip() for msg in infos[3:]]
        self.assertEqual([line.split(' ← ')[0] for line in switch_lines], [
            'cmdb:instance:access', 'cmdb:instance:apply', 'cmdb:instance:export', 'cmdb:instance:list',
            'cmdb:instance:operate'])
        export_line = [line for line in switch_lines if line.startswith('cmdb:instance:export')][0]
        self.assertEqual(export_line, 'cmdb:instance:export ← 「只读」允许→用户组 服务保障科　'
                                      '｜原默认规则：允许所有人（不再生效）　｜未覆盖所有用户')
        warnings = report.of('W')
        self.assertEqual(len(warnings), 2, warnings)
        self.assertEqual(warnings[0], '资源 HOST：1 个动作的新策略没有「对所有用户生效且不限条件」的允许规则——'
                                      '没有绑定到允许策略、或不满足其条件的用户，在这个资源上对这些动作将失去权限'
                                      '（原先走默认规则）；需要的话给其余用户也配一条策略')
        self.assertTrue(warnings[1].startswith('资源 SWITCH@ONEMODEL：5 个动作的新策略没有'))

    def test_all_user_unlimited_allow_covers_everyone(self):
        _, report = build([policy('全开', allUser=True, statements=[{'resource': 'HOST', 'level': 'read_only'}])])
        self.assertEqual(report.of('W'), [])

    def test_conditional_allow_leaves_others_uncovered(self):
        _, report = build([policy('负责人', allUser=True, statements=[
            {'resource': 'HOST', 'level': 'read_only', 'filters': '[{"owner.name":"{{.Session.User}}"}]'}])])
        self.assertEqual(report.of('W'), [
            '资源 HOST：5 个动作的新策略没有「对所有用户生效且不限条件」的允许规则——没有绑定到允许策略、'
            '或不满足其条件的用户，在这个资源上对这些动作将失去权限（原先走默认规则）；需要的话给其余用户也配一条策略'])

    def test_action_without_default_rule_has_no_replacement_note(self):
        _, report = build([policy(allUser=True, statements=[{'resource': 'HOST', 'actions': ['cmdb:object:create'],
                                                             'systemModule': 'CMDB:model'}])])
        self.assertEqual(report.of('I'), ['资源 HOST（1 个动作改由策略判定）：',
                                          '    cmdb:object:create ← 「p1」允许→所有用户'])
        self.assertEqual(report.of('W'), ['策略「p1」：对所有用户放开了写类动作 cmdb:object:create 且不限条件，请确认'])

    def test_disabled_policy_is_reported_and_excluded_from_impact(self):
        instances, report = build([policy('停用', disable=True, allUser=True)])
        self.assertEqual(report.of('I'), ['策略「停用」建好后是禁用状态：不影响现网权限，启用时才按下面的规则生效'])
        self.assertEqual(report.of('W'), [])
        self.assertIs(instances[0]['disable'], True)

    def test_risky_rules_are_warned(self):
        _, report = build([policy('写', allUser=True, statements=[{'resource': 'HOST', 'level': 'operate'}])])
        self.assertEqual(report.of('W'), [
            '策略「写」：对所有用户放开了写类动作 cmdb:instance:delete 且不限条件，请确认',
            '策略「写」：对所有用户放开了写类动作 cmdb:instance:update 且不限条件，请确认'])
        _, report = build([policy('禁', effect='deny', allUser=True,
                                  statements=[{'actions': ['cmdb:instance:create'], 'resource': 'HOST'}])])
        self.assertEqual(report.of('W'), [
            '策略「禁」：拒绝且不限条件 = 把 cmdb:instance:create 在 HOST 上整体拒绝，请确认是「禁止使用」的意思',
            '资源 HOST：1 个动作的新策略没有「对所有用户生效且不限条件」的允许规则——没有绑定到允许策略、'
            '或不满足其条件的用户，在这个资源上对这些动作将失去权限（原先走默认规则）；需要的话给其余用户也配一条策略'])
        _, report = build([policy('通配', allUser=True, statements=[
            {'actions': ['cmdb:instance:list'], 'resource': '*', 'filters': '[{}]'}])])
        self.assertEqual(report.of('W'), ['策略「通配」：resource=* 表示该动作在所有资源上生效'
                                          '（USER、USER_GROUP、ROLE@ONEMODEL 除外，通配符对它们无效）'])

    def test_without_catalog_checks_are_skipped_with_warnings(self):
        instances, report = build([policy(allUser=True, statements=[{'actions': ['cmdb:instance:list'], 'resource': 'HOST'}])],
                                  catalog=False)
        self.assertEqual(report.of('E'), [])
        self.assertTrue(any('未提供权限点目录' in m for m in report.of('W')))
        statement = instances[0]['statement'][0]
        self.assertEqual((statement['resourceType'], statement['accessLevel'], statement['systemModule']), ('', '', ''))
        instances, report = build([policy(allUser=True, statements=[{'actions': ['cmdb:instance:list']}])], catalog=False)
        self.assertTrue(any('未提供权限点目录' in m for m in report.of('W')), '没有目录也没有 resource 时仍应提醒')


class ExcelTests(TmpCase):
    def build_instances(self):
        instances, report = build([
            policy('一', user_groups=['服务保障科'],
                   statements=[{'resource': 'SWITCH@ONEMODEL', 'level': 'read_only'}]),
            policy('二', allUser=True, effect='deny',
                   statements=[{'resource': 'HOST', 'actions': ['cmdb:instance:delete'],
                                'filters': [{'osSystem': 'Windows'}]}]),
            policy('三', roles=['主机管理人员'], statements=[{'resource': 'HOST', 'level': 'all'}]),
        ])
        self.assertEqual(report.of('E'), [])
        return instances

    def test_multi_instance_layout(self):
        instances = self.build_instances()
        out = str(self.tmp / 'out.xlsx')
        self.assertEqual(tool.write_export_xlsx(out, instances), 5 + 1 + 8)
        state = snapshot(out)
        self.assertEqual((state['sheet'], state['size']), ('sheet1', (16, 21)))
        cells = state['cells']
        self.assertEqual(cells['A3'], '一')
        self.assertEqual(cells['A8'], '二')
        self.assertEqual(cells['A9'], '三')
        self.assertNotIn('A4', cells, '合并区域内只有首格有值')
        self.assertEqual(cells['U3'], '服务保障科')
        self.assertNotIn('U4', cells)
        self.assertNotIn('T3', cells, '第一条策略没有绑定角色')
        self.assertEqual(cells['T9'], '主机管理人员')
        self.assertEqual((cells['E3'], cells['F3'], cells['G3'], cells['H3'], cells['I3'], cells['J3'], cells['K3'],
                          cells['L3']), ('cmdb:instance:access', 'cmdbInstance', 'SWITCH@ONEMODEL', '[{}]', 'Read',
                                         'CMDB:instance', 'all', '[]'))
        self.assertEqual(cells['E7'], 'cmdb:instance:export')
        self.assertEqual(cells['F7'], 'cmdbObject')
        self.assertEqual((cells['E8'], cells['C8'], cells['H8'], cells['K8'], cells['M8']),
                         ('cmdb:instance:delete', 'deny', '[{"osSystem":"Windows"}]', 'yaml', 'true'))
        self.assertEqual((cells['E16'], cells['B3'], cells['M3'], cells['R3'], cells['S3']),
                         ('cmdb:instance:export', 'custom', 'false', 'false', 'normal'))
        self.assertNotIn('D3', cells, '没有备注时备注列为空')
        merges = set(state['merges'])
        for coord in ('A1:A2', 'E1:L1', 'N1:Q1', 'T1:T1', 'U1:U1', 'A3:A7', 'D3:D7', 'M3:M7', 'Q3:Q7', 'S3:S7',
                      'A9:A16', 'N9:N16'):
            self.assertIn(coord, merges)
        for coord in ('A8:A8', 'T3:T7', 'U3:U7', 'E3:E7', 'L9:L16', 'T1:T2'):
            self.assertNotIn(coord, merges)
        self.assertEqual(len(merges), 11 + 11 + 11)
        self.assertEqual(filled_coords(state),
                         {coord for coord in state['visible'] if int(coord[1:]) in (1, 2)}
                         | {c + '8' for c in ALL_LETTERS},
                         '表头可见的两行浅蓝底；只有奇数序号的策略（第二条）整行浅蓝底')
        self.assertEqual(len(filled_coords(state)), 25 + 21)
        self.assertEqual(state['visible']['A3'], (None, True, 12.0, 'center'))
        self.assertEqual(state['visible']['A8'], ('FFDBEEF4', True, 12.0, 'center'))
        self.assertEqual(state['widths'], {c: 20.0 for c in ALL_LETTERS})
        self.assertEqual(state['dvs'], [
            'B3:B1048576|"system,custom"|blank=False', 'C3:C1048576|"allow,deny"|blank=False',
            'M3:M1048576|"true,false"|blank=True', 'R3:R1048576|"true,false"|blank=True',
            'S3:S1048576|"normal,highLevel"|blank=True'])
        self.assertEqual(self.file_names(), ['out.xlsx'], '临时文件须清理')

    def test_parse_roundtrip_of_generated_file(self):
        instances = self.build_instances()
        out = str(self.tmp / 'out.xlsx')
        tool.write_export_xlsx(out, instances)
        parsed = tool.parse_export_xlsx(out)
        self.assertEqual([p['name'] for p in parsed], ['一', '二', '三'])
        self.assertEqual([len(p['statement']) for p in parsed], [5, 1, 8])
        self.assertEqual([p['role'] for p in parsed], [[], [], ['主机管理人员']])
        self.assertEqual([p['user_group'] for p in parsed], [['服务保障科'], [], []])
        self.assertEqual(parsed[1]['statement'][0]['filters'], '[{"osSystem":"Windows"}]')
        self.assertEqual(parsed[2]['statement'][-1]['action'], 'cmdb:instance:export')
        for original, read_back in zip(instances, parsed):
            got = OrderedDict((k, v) for k, v in read_back.items() if k not in ('role', 'user_group'))
            self.assertEqual(got, tool.expected_view(original))

    def test_struct_column_is_written_and_merged(self):
        prepare = OrderedDict([('name', 'n'), ('resource', 'USER'), ('filter', '[{"name":"{{.Session.User}}"}]'),
                               ('fields', ['instanceId', 'name'])])
        instances, _ = build([policy(statements=[{'resource': 'HOST', 'level': 'read_only'}],
                                     columnDBSearchPrepare=prepare)])
        out = str(self.tmp / 'prepare.xlsx')
        tool.write_export_xlsx(out, instances)
        state = snapshot(out)
        self.assertEqual((state['cells']['N3'], state['cells']['O3'], state['cells']['P3'], state['cells']['Q3']),
                         ('n', 'USER', '[{"name":"{{.Session.User}}"}]', 'instanceId;name'))
        self.assertIn('N3:N7', state['merges'])
        self.assertIn('Q3:Q7', state['merges'])
        self.assertNotIn('Q4', state['cells'])

    def test_multiple_relation_values_are_joined_with_semicolon(self):
        instances, _ = build([policy(user_groups=['服务保障科', '巡检组'], roles=['主机管理人员', '系统管理员'])])
        out = str(self.tmp / 'many.xlsx')
        tool.write_export_xlsx(out, instances)
        state = snapshot(out)
        self.assertEqual(state['cells']['T3'], '主机管理人员;系统管理员')
        self.assertEqual(state['cells']['U3'], '服务保障科;巡检组')
        parsed = tool.parse_export_xlsx(out)
        self.assertEqual(parsed[0]['role'], ['主机管理人员', '系统管理员'])
        self.assertEqual(parsed[0]['user_group'], ['服务保障科', '巡检组'])

    def test_reread_mismatch_aborts_write(self):
        """写出后回读对不上就不能落盘：目标文件不生成，临时文件清掉。"""
        from unittest.mock import patch
        instances, _ = build([policy(allUser=True)])
        out = str(self.tmp / 'guard.xlsx')
        with patch.object(tool, 'parse_export_xlsx', return_value=[]):
            with self.assertRaises(IOError) as ctx:
                tool.write_export_xlsx(out, instances)
        self.assertIn('落盘后回读校验失败', str(ctx.exception))
        self.assertIn('策略数：写入 1 条，回读 0 条', str(ctx.exception))
        self.assertEqual(self.file_names(), [])

        # 回读结果里策略名被改：逐字段比对要能指出是哪个字段
        tampered = [tool.expected_view(inst) for inst in instances]
        tampered[0]['name'] = '被改掉的策略名'
        with patch.object(tool, 'parse_export_xlsx', return_value=tampered):
            with self.assertRaises(IOError) as ctx:
                tool.write_export_xlsx(out, instances)
        self.assertIn("第 1 条策略字段 name：写入 'p1'，回读 '被改掉的策略名'", str(ctx.exception))
        self.assertEqual(self.file_names(), [])

        with patch.object(tool, 'parse_export_xlsx', side_effect=ValueError('boom')):
            with self.assertRaises(IOError) as ctx:
                tool.write_export_xlsx(out, instances)
        self.assertIn('回读失败：boom', str(ctx.exception))
        self.assertIn('Traceback', str(ctx.exception))
        self.assertEqual(self.file_names(), [])

        self.assertEqual(tool.write_export_xlsx(out, instances), 5, '不打补丁时正常写出')
        self.assertEqual(self.file_names(), ['guard.xlsx'])

    def test_rejects_non_policy_workbook(self):
        import openpyxl
        wb = openpyxl.Workbook()
        wb.active['A1'] = '别的东西'
        path = str(self.tmp / 'other.xlsx')
        wb.save(path)
        with self.assertRaises(ValueError) as ctx:
            tool.parse_export_xlsx(path)
        self.assertIn('没有「策略名」列', str(ctx.exception))

    def test_workbook_without_merges_reads_header_as_data(self):
        """平台导入靠普通列的纵向合并判断表头占几行、一条策略占几行（instance_reader.go:363-371,185-196）。

        没有合并区域时表头只算 1 行：第二行子表头被当成一条策略（策略名为空，平台导入会报必填字段为空），
        规则的后续行也各算一条策略。parse 如实复刻，所以本工具写出的文件必须带合并区域。
        """
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'sheet1'
        col_no = 1
        for col in tool.COLUMNS:
            if col.width == 1:
                ws.cell(1, col_no, col.header)
                ws.cell(2, col_no, '' if col.kind == 'scalar' else col.sub[0][1])
            else:
                for k, (_, sub_header, _) in enumerate(col.sub):
                    ws.cell(1, col_no + k, col.header if k == 0 else '')
                    ws.cell(2, col_no + k, sub_header)
            col_no += col.width
        ws['A3'], ws['B3'], ws['C3'], ws['E3'], ws['G3'] = '甲', 'custom', 'allow', 'cmdb:instance:access', 'HOST'
        ws['E4'], ws['G4'] = 'cmdb:instance:list', 'HOST'
        ws['A5'], ws['B5'], ws['C5'], ws['T5'] = '乙', 'custom', 'deny', '主机管理人员'
        path = str(self.tmp / 'flat.xlsx')
        wb.save(path)
        parsed = tool.parse_export_xlsx(path)
        self.assertEqual([p['name'] for p in parsed], ['', '甲', '', '乙'])
        self.assertEqual(parsed[0]['statement'], [OrderedDict([
            ('action', '权限点'), ('resourceType', '资源类型'), ('resource', '授权对象'), ('filters', '过滤条件'),
            ('accessLevel', '动作点类型'), ('systemModule', '功能模块'), ('extraFilterType', '额外信息, 资源过滤类型'),
            ('extraRelationPath', '额外信息, cmdb资源关系路径')])], '第二行子表头被读成一条规则')
        self.assertEqual(parsed[0]['role'], ['名称'])
        self.assertEqual(parsed[1]['statement'], [OrderedDict([('action', 'cmdb:instance:access'), ('resource', 'HOST')])])
        self.assertEqual(parsed[2]['statement'], [OrderedDict([('action', 'cmdb:instance:list'), ('resource', 'HOST')])])
        self.assertEqual(parsed[3]['role'], ['主机管理人员'])

    def test_star_prefixed_headers_are_accepted(self):
        """平台导入模板的必填列表头带 * 前缀，匹配表头时应忽略（instance_reader.go:538-543）。"""
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        col_no = 1
        for col in tool.COLUMNS:
            if col.width == 1:
                ws.cell(1, col_no, ('*' if col.required else '') + col.header)
                ws.cell(2, col_no, '' if col.kind == 'scalar' else col.sub[0][1])
            else:
                for k, (_, sub_header, _) in enumerate(col.sub):
                    ws.cell(1, col_no + k, (('*' if col.required else '') + col.header) if k == 0 else '')
                    ws.cell(2, col_no + k, sub_header)
            col_no += col.width
        ws['A3'], ws['B3'], ws['C3'], ws['E3'] = '甲', 'custom', 'allow', 'cmdb:instance:access'
        path = str(self.tmp / 'star.xlsx')
        wb.save(path)
        parsed = tool.parse_export_xlsx(path)
        self.assertEqual([p['name'] for p in parsed], ['', '甲'])
        self.assertEqual((parsed[1]['name'], parsed[1]['policyType'], parsed[1]['effect'],
                          parsed[1]['statement'][0]['action']), ('甲', 'custom', 'allow', 'cmdb:instance:access'))


class ExplainTests(TmpCase):
    def test_explain_uses_subject_names_and_level_hints(self):
        instances, _ = build([
            policy('【示例】只读', user_groups=['服务保障科'], memo='备注一',
                   statements=[{'resource': 'SWITCH@ONEMODEL', 'level': 'read_only'}]),
            policy('【示例】禁删', effect='deny', allUser=True, disable=True,
                   statements=[{'resource': 'HOST', 'actions': ['cmdb:instance:delete'],
                                'filters': [{'osSystem': 'Windows'}]}]),
        ])
        lines = tool.explain_instances(instances, make_ctx()['catalog'])
        text = '\n'.join(lines)
        self.assertEqual(lines[0], '共 2 条策略')
        self.assertIn('策略 1：「【示例】只读」', text)
        self.assertIn('判定效果：allow（允许）    类型：custom    状态：启用', text)
        self.assertIn('生效主体：用户组 服务保障科', text)
        self.assertNotIn('65eb84fe485ed', text)
        self.assertIn('备注：备注一', text)
        self.assertIn('对 SWITCH@ONEMODEL　[只读]：cmdb:instance:access（权限点 cmdb:instance:access）、'
                      'cmdb:instance:apply（权限点 cmdb:instance:apply）', text)
        self.assertIn('条件：全部实例', text)
        self.assertIn('判定效果：deny（拒绝）    类型：custom    状态：已禁用', text)
        self.assertIn('生效主体：所有用户', text)
        self.assertIn('对 HOST：cmdb:instance:delete（权限点 cmdb:instance:delete）', text)
        self.assertIn('条件：[{"osSystem":"Windows"}]', text)
        self.assertEqual(lines[-1], '规则合计 6 条（Excel 里一条规则一行）')

    def test_level_hints(self):
        hint = tool._level_hint
        self.assertEqual(hint(tool.BUNDLES['read_only']), '只读')
        self.assertEqual(hint(tool.BUNDLES['operate']), '可管理（增改删查）')
        self.assertEqual(hint(tool.BUNDLES['all']), '全权限（含新建、导出）')
        self.assertEqual(hint(['cmdb:instance:update', 'cmdb:instance:delete']), '自定义动作组合')
        self.assertEqual(hint(['cmdb:instance:delete']), '')
        self.assertEqual(hint(['other:thing', 'cmdb:instance:delete']), '')
        self.assertEqual(hint([]), '')

    def test_explain_from_parsed_instances(self):
        parsed_style = OrderedDict([('name', 'x'), ('effect', 'allow'), ('disable', 'true'), ('allUser', 'true'),
                                    ('role', [{'instanceId': '6536d8f81e651', 'role': '主机管理人员'}]),
                                    ('statement', [{'resource': 'HOST', 'action': 'cmdb:instance:update'},
                                                   {'resource': 'HOST', 'action': 'cmdb:instance:delete'}])])
        text = '\n'.join(tool.explain_instances([parsed_style], {}))
        self.assertIn('状态：已禁用', text)
        self.assertIn('生效主体：所有用户、角色 主机管理人员', text)
        self.assertIn('对 HOST　[自定义动作组合]：cmdb:instance:update、cmdb:instance:delete', text)
        bare = OrderedDict([('name', 'y'), ('effect', 'deny'), ('statement', [])])
        self.assertIn('生效主体：未绑定任何主体（不会生效）', '\n'.join(tool.explain_instances([bare], {})))
        self.assertIn('规则合计 0 条', '\n'.join(tool.explain_instances([], {})))

    def test_explain_from_generated_xlsx_shows_relation_names(self):
        instances, _ = build([policy(roles=['主机管理人员'])])
        out = str(self.tmp / 'e.xlsx')
        tool.write_export_xlsx(out, instances)
        code, stdout, _ = self.run_tool('explain', '--xlsx', out)
        self.assertEqual(code, tool.EXIT_OK)
        self.assertIn('生效主体：角色 主机管理人员', stdout)
        self.assertIn('[只读]', stdout)


class OwnSpecTests(TmpCase):
    """relations / own-spec：给一批模型配「仅创建者或关联用户可操作」时的关系分析与规格生成。"""
    USER_TOKEN = '{{.Session.User}}'
    INSTANCE_ACTIONS = ['cmdb:instance:access', 'cmdb:instance:apply', 'cmdb:instance:list',
                        'cmdb:instance:operate', 'cmdb:instance:update', 'cmdb:instance:delete']

    @staticmethod
    def _model(object_id, name, parents=(), user=(), group=(), reverse=(), system=''):
        rels = [{'left_object_id': object_id, 'right_object_id': 'USER', 'left_id': side, 'right_id': 'role'} for side in user]
        rels += [{'left_object_id': object_id, 'right_object_id': 'USER_GROUP', 'left_id': side, 'right_id': 'member'} for side in group]
        rels += [{'left_object_id': left, 'right_object_id': object_id, 'left_id': left_id, 'right_id': right_id}
                 for left, left_id, right_id in reverse]
        return {'code': 0, 'data': {'objectId': object_id, 'name': name, 'isAbstract': False, 'system': system,
                                   'parentObjectIds': list(parents), 'attrList': [], 'relation_list': rels}}

    def model_dir(self, with_orphan=True):
        """合成的模型详情目录：RESOURCE 是根（自身也出现在 parentObjectIds 里，模拟现网数据）。"""
        models = [
            self._model('RESOURCE@ONEMODEL', '资源', parents=('RESOURCE@ONEMODEL',), user=['owner']),
            self._model('ARTIFACT_INST@ONEMODEL', '制品实例', parents=('RESOURCE@ONEMODEL',)),
            self._model('BASE_ASSET@ONEMODEL', '基础资产', parents=('RESOURCE@ONEMODEL',), user=['assetOwner'], group=['someGroup']),
            self._model('DB2@ONEMODEL', 'DB2实例', parents=('ARTIFACT_INST@ONEMODEL', 'RESOURCE@ONEMODEL')),
            self._model('SWITCH@ONEMODEL', '交换机', parents=('BASE_ASSET@ONEMODEL', 'RESOURCE@ONEMODEL'), user=['_host_switch']),
            self._model('SHARE_DISK@ONEMODEL', '共享盘', group=['members']),
            self._model('USER', '用户', reverse=[('USER_GROUP', '_members', '__members_USER_GROUP')]),
            self._model('USER_GROUP', '用户组', user=['_members']),
            self._model('CLOUD_CDN@ONEMODEL', '云内容分发网络', system='cloud'),
        ]
        if with_orphan:
            models.append(self._model('ORPHAN@ONEMODEL', '孤儿', parents=('MISSING_PARENT@ONEMODEL',)))
        folder = self.tmp / 'models'
        folder.mkdir(exist_ok=True)
        for item in models:
            (folder / (item['data']['objectId'] + '.json')).write_text(json.dumps(item, ensure_ascii=False), encoding='utf-8')
        return folder

    def ids_file(self, ids):
        path = self.tmp / 'ids.txt'
        path.write_text('# 注释行\n' + '\n'.join(ids) + '\n', encoding='utf-8')
        return str(path)

    def full_ids(self):
        return ['DB2@ONEMODEL', 'SWITCH@ONEMODEL', 'SHARE_DISK@ONEMODEL', 'USER', 'USER_GROUP', 'ORPHAN@ONEMODEL',
                'CLOUD_CDN@ONEMODEL', 'GHOST@ONEMODEL', 'DB2@ONEMODEL']

    def test_relations_reports_effective_user_relations(self):
        out_json = str(self.tmp / 'analysis.json')
        code, stdout, stderr = self.run_tool('relations', '--model-dir', str(self.model_dir()), '--object-ids', self.ids_file(self.full_ids()),
                                             '--out', out_json)
        self.assertEqual(code, tool.EXIT_OK, stderr)
        lines = stdout.splitlines()
        self.assertEqual(lines[0], '模型清单 8 个；分析 7 个；没有详情文件的 1 个：GHOST@ONEMODEL')
        self.assertEqual(lines[1], '有指向用户的关系 3 个；只有用户组关系 1 个；两类都没有 2 个（另有特殊模型 2 个：USER、USER_GROUP）')
        rows = {ln.split()[1]: ln for ln in lines if ln[:1].isdigit()}
        self.assertEqual(len(rows), 7)
        self.assertIn('owner', rows['DB2@ONEMODEL'])
        self.assertIn('父模型', lines[2])
        self.assertIn('ARTIFACT_INST@ONEMODEL、RESOURCE@ONEMODEL', rows['DB2@ONEMODEL'], '关系沿父模型继承，父模型链要列出来')
        self.assertIn('_host_switch、assetOwner、owner', rows['SWITCH@ONEMODEL'])
        self.assertIn('someGroup', rows['SWITCH@ONEMODEL'], '指向用户组的关系单列，不计入「指向用户」')
        self.assertIn('members', rows['SHARE_DISK@ONEMODEL'])
        self.assertIn('（特殊模型）', rows['USER'])
        self.assertIn('_members', rows['USER_GROUP'], 'USER_GROUP → USER 的 _members 是「组成员指向用户」')
        self.assertIn('是', rows['CLOUD_CDN@ONEMODEL'], '带 system 标记的是隐藏模型')
        self.assertTrue(any(ln.startswith('提醒：缺少父模型详情，继承关系未计入：MISSING_PARENT@ONEMODEL') for ln in lines))
        analysis = json.loads(Path(out_json).read_text(encoding='utf-8'), object_pairs_hook=OrderedDict)
        self.assertEqual(analysis['missing'], ['GHOST@ONEMODEL'])
        self.assertEqual(analysis['needParents'], ['MISSING_PARENT@ONEMODEL'])
        db2 = analysis['models'][0]
        self.assertEqual(list(db2.keys()), ['objectId', 'name', 'isAbstract', 'system', 'ancestors', 'userRelations', 'groupRelations', 'unresolvedParents'])
        self.assertEqual((db2['ancestors'], db2['userRelations'], db2['groupRelations'], db2['unresolvedParents']),
                         (['ARTIFACT_INST@ONEMODEL', 'RESOURCE@ONEMODEL'], ['owner'], [], []))
        orphan = [m for m in analysis['models'] if m['objectId'] == 'ORPHAN@ONEMODEL'][0]
        self.assertEqual(orphan['unresolvedParents'], ['MISSING_PARENT@ONEMODEL'])

    def test_relations_accepts_export_json_and_dir_pointer_file(self):
        folder = self.model_dir()
        export = self.tmp / 'export.json'
        export.write_text(json.dumps([{'objectId': 'DB2@ONEMODEL', 'name': 'DB2实例'}, {'objectId': 'SHARE_DISK@ONEMODEL'}]), encoding='utf-8')
        pointer = self.tmp / 'dir.txt'
        pointer.write_text(str(folder) + '\n', encoding='utf-8')
        code, stdout, stderr = self.run_tool('relations', '--model-dir', str(pointer), '--object-ids', str(export))
        self.assertEqual(code, tool.EXIT_OK, stderr)
        self.assertEqual(stdout.splitlines()[0], '模型清单 2 个；分析 2 个；没有详情文件的 0 个')
        self.assertIn('members', stdout, 'SHARE_DISK 的组成员关系')
        code, _, err = self.run_tool('relations', '--model-dir', str(self.tmp / 'nope'), '--object-ids', str(export))
        self.assertEqual(code, tool.EXIT_ERROR)
        self.assertIn('model-dir 不是目录', err)

    def own_spec(self, *extra, with_orphan=False, ids=None):
        out = str(self.tmp / 'policies.json')
        code, stdout, stderr = self.run_tool(
            'own-spec', '--model-dir', str(self.model_dir(with_orphan=with_orphan)), '--object-ids', self.ids_file(ids or self.full_ids()),
            '--name-prefix', '【E2E】', '--out', out, *extra)
        spec = json.loads(Path(out).read_text(encoding='utf-8'), object_pairs_hook=OrderedDict) if Path(out).is_file() else None
        return code, stdout, stderr, spec

    def test_own_spec_generates_one_policy_per_model(self):
        code, stdout, stderr, spec = self.own_spec()
        self.assertEqual(code, tool.EXIT_OK, stderr + stdout)
        self.assertEqual(stdout.splitlines()[0], '== 已生成 6 条策略（40 条规则）→ %s ==' % (self.tmp / 'policies.json'))
        self.assertEqual(stdout.splitlines()[1], '  带指向用户的关系 2 个；只能靠创建者的 2 个；特殊模型 2 个（USER、USER_GROUP）')
        self.assertEqual(stdout.splitlines()[2], '  没有详情文件、未生成 2 个：ORPHAN@ONEMODEL、GHOST@ONEMODEL', '这个目录没建孤儿模型，它和清单外的模型一样算「没有详情」')
        self.assertEqual(stdout.splitlines()[3], '  下一步：check / build --spec %s --catalog <权限点目录>，让平台校验后再导入。' % (self.tmp / 'policies.json'))
        # 建了孤儿模型并显式排除：算「按参数跳过」
        code, stdout2, _, spec2 = self.own_spec('--exclude', 'ORPHAN@ONEMODEL', with_orphan=True)
        self.assertEqual(code, tool.EXIT_OK, stdout2)
        self.assertEqual(spec2, spec)
        self.assertEqual(stdout2.splitlines()[2:4], ['  按参数跳过 1 个：ORPHAN@ONEMODEL', '  没有详情文件、未生成 1 个：GHOST@ONEMODEL'])
        self.assertEqual(list(spec.keys()), ['_说明', 'policies'])
        policies = OrderedDict((p['name'], p) for p in spec['policies'])
        self.assertEqual([p['statements'][0]['resource'] for p in spec['policies']],
                         ['DB2@ONEMODEL', 'SWITCH@ONEMODEL', 'SHARE_DISK@ONEMODEL', 'USER', 'USER_GROUP', 'CLOUD_CDN@ONEMODEL'], '按清单顺序、去重')
        for p in spec['policies']:
            self.assertEqual((p['effect'], p['allUser'], p['disable']), ('allow', True, False))
            self.assertTrue(p['name'].startswith('【E2E】') and p['name'].endswith(' 仅创建者或关联用户可操作'))
        db2 = policies['【E2E】DB2@ONEMODEL 仅创建者或关联用户可操作']
        self.assertEqual(db2['memo'], 'DB2@ONEMODEL（DB2实例）只有创建者或与实例有用户关系的用户才能增删改查；用户关系：owner')
        self.assertEqual([list(s.keys()) for s in db2['statements']], [['resource', 'actions', 'filters']] * 2)
        self.assertEqual(db2['statements'][0], OrderedDict([
            ('resource', 'DB2@ONEMODEL'), ('actions', self.INSTANCE_ACTIONS),
            ('filters', [OrderedDict([('$or', [OrderedDict([('creator', self.USER_TOKEN)]),
                                                   OrderedDict([('owner.name', self.USER_TOKEN)])])])])]))
        self.assertEqual(db2['statements'][1], OrderedDict([
            ('resource', 'DB2@ONEMODEL'), ('actions', ['cmdb:instance:create', 'cmdb:instance:export']), ('filters', '[{}]')]))
        switch = policies['【E2E】SWITCH@ONEMODEL 仅创建者或关联用户可操作']
        self.assertEqual([list(c.keys())[0] for c in switch['statements'][0]['filters'][0]['$or']],
                         ['creator', '_host_switch.name', 'assetOwner.name', 'owner.name'], '自身关系在前，继承的在后')
        self.assertNotIn('someGroup', json.dumps(switch, ensure_ascii=False), '用户组关系不写进条件')
        share = policies['【E2E】SHARE_DISK@ONEMODEL 仅创建者或关联用户可操作']
        self.assertEqual(share['statements'][0]['filters'], [OrderedDict([('creator', self.USER_TOKEN)])], '只有创建者时不套 $or')
        self.assertEqual(share['memo'], 'SHARE_DISK@ONEMODEL（共享盘）只有创建者或与实例有用户关系的用户才能增删改查；用户关系：无')

    def test_own_spec_special_models_use_their_own_actions_and_cover_list(self):
        _, _, _, spec = self.own_spec()
        policies = OrderedDict((p['statements'][0]['resource'], p) for p in spec['policies'])
        user = policies['USER']
        self.assertEqual(len(user['statements']), 1)
        self.assertEqual(user['statements'][0]['actions'], ['cmdb:instance:list', 'permission:access_user',
                                                          'permission:update_user', 'permission:delete_user'])
        self.assertEqual(user['statements'][0]['filters'], [OrderedDict([('$or', [OrderedDict([('name', self.USER_TOKEN)]),
                                                                                      OrderedDict([('creator', self.USER_TOKEN)])])])])
        self.assertIn('用户关系：name（本人用户记录）', user['memo'])
        group = policies['USER_GROUP']
        self.assertEqual(group['statements'][0]['actions'], ['cmdb:instance:list', 'permission:access_user_group',
                                                           'permission:update_user_group', 'permission:delete_user_group'])
        self.assertEqual([list(c.keys())[0] for c in group['statements'][0]['filters'][0]['$or']], ['_members.name', 'creator'])
        self.assertIn('用户关系：_members（本人所在用户组）', group['memo'])

    def test_own_spec_refuses_when_parent_detail_is_missing(self):
        code, stdout, stderr, spec = self.own_spec(with_orphan=True)
        self.assertEqual(code, tool.EXIT_INVALID)
        self.assertIsNone(spec, '拒绝时不落盘')
        self.assertTrue(stdout.splitlines()[0].startswith('== 无法生成：1 个模型的父模型详情缺失'))
        self.assertIn('[E] ORPHAN@ONEMODEL 缺少父模型详情：MISSING_PARENT@ONEMODEL', stdout)
        self.assertIn('可加 --allow-unresolved', stdout)
        code, stdout, _, spec = self.own_spec('--allow-unresolved', with_orphan=True)
        self.assertEqual(code, tool.EXIT_OK, stdout)
        self.assertEqual(len(spec['policies']), 7)
        orphan = [p for p in spec['policies'] if p['name'].startswith('【E2E】ORPHAN@ONEMODEL')][0]
        self.assertEqual(orphan['statements'][0]['filters'], [OrderedDict([('creator', self.USER_TOKEN)])])

    def test_own_spec_only_exclude_disable_and_no_prefix(self):
        code, stdout, stderr, spec = self.own_spec('--only', 'DB2@ONEMODEL,SHARE_DISK@ONEMODEL,ORPHAN@ONEMODEL', '--exclude', 'ORPHAN@ONEMODEL',
                                                  '--disable', with_orphan=True, ids=['DB2@ONEMODEL', 'SHARE_DISK@ONEMODEL', 'ORPHAN@ONEMODEL', 'USER'])
        self.assertEqual(code, tool.EXIT_OK, stderr)
        self.assertIn('  按参数跳过 2 个：ORPHAN@ONEMODEL、USER', stdout, '--only 之外的与 --exclude 的都算跳过')
        self.assertEqual([p['statements'][0]['resource'] for p in spec['policies']], ['DB2@ONEMODEL', 'SHARE_DISK@ONEMODEL'])
        self.assertEqual([p['disable'] for p in spec['policies']], [True, True])
        folder = self.model_dir(with_orphan=False)
        out = str(self.tmp / 'plain.json')
        code, stdout, _ = self.run_tool('own-spec', '--model-dir', str(folder), '--object-ids', self.ids_file(['USER', 'CLOUD_CDN@ONEMODEL']),
                                           '--out', out)
        self.assertEqual(code, tool.EXIT_OK, stdout)
        plain = json.loads(Path(out).read_text(encoding='utf-8'), object_pairs_hook=OrderedDict)
        self.assertEqual([p['name'] for p in plain['policies']], ['USER 仅创建者或关联用户可操作', 'CLOUD_CDN@ONEMODEL 仅创建者或关联用户可操作'])
        self.assertIn('策略名前缀：\'\'', plain['_说明'])

    def test_own_spec_generates_nothing_exits_2(self):
        code, stdout, _, spec = self.own_spec(ids=['GHOST@ONEMODEL'])
        self.assertEqual(code, tool.EXIT_INVALID)
        self.assertIsNone(spec)
        self.assertIn('== 没有生成任何策略，未写文件 ==', stdout)
        self.assertIn('没有详情文件、未生成 1 个：GHOST@ONEMODEL', stdout)
        code, stdout, _ = self.run_tool('relations', '--model-dir', str(self.model_dir()), '--object-ids', self.ids_file(['GHOST@ONEMODEL']))
        self.assertEqual(code, tool.EXIT_INVALID)
        self.assertEqual(stdout.splitlines()[0], '模型清单 1 个；分析 0 个；没有详情文件的 1 个：GHOST@ONEMODEL')

    def test_generated_spec_passes_check(self):
        _, _, _, spec = self.own_spec()
        spec_path = str(self.tmp / 'spec.json')
        Path(spec_path).write_text(json.dumps(spec, ensure_ascii=False), encoding='utf-8')
        code, stdout, stderr = self.run_tool('check', '--spec', spec_path, '--catalog', self.write_ndjson('a.ndjson', catalog_rows()))
        self.assertEqual(code, tool.EXIT_OK, stdout + stderr)
        self.assertEqual(stdout.splitlines()[0], '== 校验结果：通过 ==')
        self.assertIn('资源 USER（4 个动作改由策略判定）', stdout)
        self.assertIn('资源 DB2@ONEMODEL（8 个动作改由策略判定）', stdout)
        instances, report = tool.build_from_spec(spec, tool._make_ctx(argparse.Namespace(catalog=[], groups=None, roles=None, existing=None, allow_overwrite=False)))
        self.assertEqual(report.of('E'), [])
        self.assertEqual(len(instances), 6)

    def test_help_explains_both_subcommands(self):
        for args in (['relations', '--help'], ['own-spec', '--help']):
            proc = subprocess.run([sys.executable, '-B', str(SOURCE)] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  universal_newlines=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn('object_model detail', proc.stdout)
            self.assertIn('--object-ids', proc.stdout)
        proc = subprocess.run([sys.executable, '-B', str(SOURCE), 'own-spec', '--help'], stdout=subprocess.PIPE, universal_newlines=True)
        for expected in ('新建、导出对所有人生效', 'USER/USER_GROUP是特殊模型', '本人用户记录', '默认拒绝', '--allow-unresolved',
                         '--name-prefix', '退出码：0=已生成；2=没有生成任何策略'):
            self.assertIn(expected, ''.join(proc.stdout.split()))
        proc = subprocess.run([sys.executable, '-B', str(SOURCE), '--help'], stdout=subprocess.PIPE, universal_newlines=True)
        self.assertIn('own-spec --model-dir models --object-ids object-ids.txt --name-prefix "【E2E】" --out policies.json', proc.stdout)


class ActualRuleTests(TmpCase):
    """own-spec --rule actual：关系人按每个模型实际有的关系找，不统一套某个关系。"""
    SYSTEM, APP, SSET, SVC, HOST = 'APP_SYSTEM@ONEMODEL', 'APPLICATION@ONEMODEL', 'SERVICE_SET@ONEMODEL', 'SERVICE@ONEMODEL', 'HOST'

    @staticmethod
    def _model(object_id, name, parents=(), fwd=(), rev=()):
        rels = [{'left_object_id': object_id, 'right_object_id': target, 'left_id': side, 'right_id': 'far', 'left_name': label}
                for side, target, label in fwd]
        rels += [{'left_object_id': left, 'left_id': left_id, 'left_name': label, 'right_object_id': object_id, 'right_id': right_id}
                 for left, left_id, right_id, label in rev]
        return {'code': 0, 'data': {'objectId': object_id, 'name': name, 'isAbstract': False, 'system': '',
                                   'parentObjectIds': list(parents), 'attrList': [], 'relation_list': rels}}

    def models(self):
        """合成的部署链：系统 ← 服务集 ← 主机 / 应用服务；Redis 部署在主机上。"""
        return [
            self._model(self.SYSTEM, '系统', fwd=[('developer', 'USER', '开发负责人'), ('owner', 'USER', '运维负责人'),
                                                 ('ownership', 'USER', '产权归属单位负责人'), ('serviceSets', self.SSET, '服务集列表')]),
            self._model(self.SSET, '服务集', fwd=[('system', self.SYSTEM, '应用系统'), ('hosts', self.HOST, '主机列表'),
                                                ('services', self.SVC, '关联服务'), ('owners', 'USER', '运维负责人')]),
            self._model(self.APP, '应用', fwd=[('system', self.SYSTEM, '系统'), ('services', self.SVC, '应用服务'),
                                            ('owner', 'USER', '运维负责人')]),
            self._model(self.SVC, '服务', fwd=[('serviceSets', self.SSET, '所属服务集'), ('relatedHost', self.HOST, '所属主机'),
                                            ('owner', 'USER', '负责人')]),
            self._model(self.HOST, '主机', fwd=[('serviceSets', self.SSET, '服务集'), ('system', self.SYSTEM, '所属系统'),
                                            ('deployedServices', self.SVC, '部署服务'), ('services', self.SVC, '关联服务'),
                                            ('LOGICAL_HOST', self.HOST, '虚拟机'), ('owner', 'USER', '运维负责人')]),
            self._model('ARTIFACT_INST@ONEMODEL', '制品实例', parents=('RESOURCE@ONEMODEL',), fwd=[('owner', 'USER', '负责人')]),
            self._model('REDIS@ONEMODEL', 'Redis', parents=('ARTIFACT_INST@ONEMODEL', 'RESOURCE@ONEMODEL'),
                        fwd=[('host', self.HOST, '部署主机'), ('relat_host', self.HOST, '关联主机'),
                             ('deployedServices', self.SVC, '所属应用服务'), ('services', self.SVC, '关联服务'), ('owner', 'USER', '负责人')]),
            self._model('SWITCH@ONEMODEL', '交换机', fwd=[('assetOwner', 'USER', '负责人'), ('_switch_host', self.HOST, '关联交换机')]),
            self._model('WEBSITE@ONEMODEL', '网站', fwd=[('administrators', 'USER', '管理员'), ('maintainer', 'USER', '维护人')]),
            self._model('API@ONEMODEL', '接口'),
            self._model('USER_GROUP', '用户组', fwd=[('_members', 'USER', '用户组成员')]),
            self._model('ORGANIZATION@EASYOPS', '组织架构', fwd=[('_DEPARTMENT_MEMBER', 'USER', '组织架构部门成员'),
                                                            ('_UNIT_MEMBER', 'USER', '组织架构单位成员')]),
            # 这个用户模型只有「部门」一侧的关系，没有「单位」：对应的路径应被去掉并提醒
            self._model('USER', '用户', rev=[('ORGANIZATION@EASYOPS', '_DEPARTMENT_MEMBER', '_ORGANIZATION_DEPARTMENT', '组织架构部门成员')]),
        ]

    def write_models(self, models=None):
        folder = self.tmp / 'models'
        folder.mkdir(exist_ok=True)
        for item in (models if models is not None else self.models()):
            (folder / (item['data']['objectId'] + '.json')).write_text(json.dumps(item, ensure_ascii=False), encoding='utf-8')
        return folder

    def run_actual(self, models=None, *extra):
        folder = self.write_models(models)
        ids = [item['data']['objectId'] for item in (models if models is not None else self.models())]
        ids_path = self.tmp / 'ids.txt'
        ids_path.write_text('\n'.join(ids) + '\n', encoding='utf-8')
        out = str(self.tmp / 'policies.json')
        code, stdout, stderr = self.run_tool('own-spec', '--rule', 'actual', '--model-dir', str(folder),
                                             '--object-ids', str(ids_path), '--out', out, *extra)
        spec = json.loads(Path(out).read_text(encoding='utf-8')) if Path(out).is_file() else None
        return code, stdout, stderr, spec

    @staticmethod
    def keys(spec, object_id):
        """某模型实例级规则的过滤条件里并列的各子句（保留顺序）"""
        policy = [p for p in spec['policies'] if p['statements'][0]['resource'] == object_id][0]
        filters = policy['statements'][0]['filters'][0]
        return [next(iter(clause)) if isinstance(clause, dict) else clause for clause in (filters['$or'] if '$or' in filters else [filters])]

    @staticmethod
    def actions(spec, object_id):
        return [p for p in spec['policies'] if p['statements'][0]['resource'] == object_id][0]['statements'][0]['actions']

    def test_middleware_follows_every_upward_chain_to_the_system_owner(self):
        code, stdout, _stderr, spec = self.run_actual()
        self.assertEqual(code, 0, stdout)
        self.assertEqual(self.keys(spec, 'REDIS@ONEMODEL'), [
            'creator',
            'deployedServices.serviceSets.system.owner.name',
            'host.serviceSets.system.owner.name',      # redis.主机.服务集.系统.负责人
            'host.system.owner.name',
            'relat_host.serviceSets.system.owner.name',
            'relat_host.system.owner.name',
            'services.serviceSets.system.owner.name'])
        self.assertEqual(spec['systemRoles'], ['owner'])

    def test_downward_relations_are_not_chains(self):
        code, stdout, _stderr, spec = self.run_actual()
        self.assertEqual(code, 0, stdout)
        self.assertEqual(self.keys(spec, self.HOST), [
            'creator', 'deployedServices.serviceSets.system.owner.name', 'serviceSets.system.owner.name',
            'services.serviceSets.system.owner.name', 'system.owner.name'])          # 不含「虚拟机」和主机自己的负责人
        self.assertEqual(self.keys(spec, self.SSET), ['creator', 'system.owner.name'])  # 不含「主机列表」「关联服务」和自己的运维负责人
        self.assertEqual(self.keys(spec, self.APP), ['creator', 'system.owner.name'])
        self.assertEqual(self.keys(spec, self.SYSTEM), ['creator', 'owner.name'])    # 不含开发负责人、产权归属单位负责人

    def test_devices_use_owner_like_relations_only(self):
        code, stdout, _stderr, spec = self.run_actual()
        self.assertEqual(code, 0, stdout)
        self.assertEqual(self.keys(spec, 'SWITCH@ONEMODEL'), ['creator', 'assetOwner.name'])
        self.assertEqual(self.keys(spec, 'WEBSITE@ONEMODEL'), ['creator', 'administrators.name'])   # 「维护人」不算
        self.assertEqual(self.keys(spec, 'API@ONEMODEL'), ['creator'])
        reminder = [line for line in stdout.splitlines() if '没有使用这条链路' in line]
        self.assertEqual(len(reminder), 1, stdout)
        self.assertIn('SWITCH@ONEMODEL', reminder[0])
        self.assertNotIn('API@ONEMODEL', reminder[0])
        self.assertIn('只能靠创建者判断的 1 个：API@ONEMODEL', stdout)

    def test_group_organization_and_user_models(self):
        code, stdout, _stderr, spec = self.run_actual()
        self.assertEqual(code, 0, stdout)
        self.assertEqual(self.keys(spec, 'USER_GROUP'), ['creator', '_members.name'])
        self.assertIn('permission:access_user_group', self.actions(spec, 'USER_GROUP'))
        self.assertEqual(self.keys(spec, 'ORGANIZATION@EASYOPS'), ['creator', '_DEPARTMENT_MEMBER.name', '_UNIT_MEMBER.name'])
        self.assertIn('cmdb:instance:update', self.actions(spec, 'ORGANIZATION@EASYOPS'))
        self.assertEqual(self.keys(spec, 'USER'), ['creator', 'name', '_ORGANIZATION_DEPARTMENT._DEPARTMENT_MEMBER.name'])
        self.assertIn('permission:access_user', self.actions(spec, 'USER'))
        self.assertIn('已去掉：USER 上的 _ORGANIZATION_UNIT._UNIT_MEMBER.name', stdout)
        for oid in ('USER', 'USER_GROUP', 'ORGANIZATION@EASYOPS'):
            self.assertEqual(self.actions(spec, oid).count('cmdb:instance:list'), 1)

    def test_system_roles_are_limited_to_those_on_the_system(self):
        _code, _stdout, _stderr, spec = self.run_actual(None, '--system-roles', 'owner,owner_a')
        self.assertEqual(spec['systemRoles'], ['owner'])
        models = self.models()
        system = models[0]
        system['data']['relation_list'].insert(0, {'left_object_id': self.SYSTEM, 'right_object_id': 'USER',
                                                   'left_id': 'owner_a', 'right_id': 'far', 'left_name': '负责人A'})
        _code, _stdout, _stderr, spec = self.run_actual(models)
        self.assertEqual(spec['systemRoles'], ['owner', 'owner_a'])
        self.assertIn('relat_host.serviceSets.system.owner_a.name', self.keys(spec, 'REDIS@ONEMODEL'))
        self.assertEqual(len(self.keys(spec, 'REDIS@ONEMODEL')), 1 + 6 * 2)
        self.assertEqual(self.keys(spec, self.SYSTEM), ['creator', 'owner.name', 'owner_a.name'])

    def test_blocked_while_a_chain_model_detail_is_missing(self):
        folder = self.write_models()
        (folder / (self.SVC + '.json')).unlink()
        ids_path = self.tmp / 'ids.txt'
        ids_path.write_text('REDIS@ONEMODEL\n' + self.HOST + '\n', encoding='utf-8')
        out = str(self.tmp / 'policies.json')
        code, stdout, _stderr = self.run_tool('own-spec', '--rule', 'actual', '--model-dir', str(folder),
                                              '--object-ids', str(ids_path), '--out', out)
        self.assertEqual(code, 2, stdout)
        self.assertIn('缺少 %s 的详情' % self.SVC, stdout)
        self.assertFalse(Path(out).exists())
        code, stdout, _stderr = self.run_tool('own-spec', '--rule', 'actual', '--model-dir', str(folder),
                                              '--object-ids', str(ids_path), '--out', out, '--allow-unresolved')
        self.assertEqual(code, 0, stdout)
        keys = self.keys(json.loads(Path(out).read_text(encoding='utf-8')), 'REDIS@ONEMODEL')
        self.assertEqual(keys, ['creator', 'host.serviceSets.system.owner.name', 'host.system.owner.name',
                                'relat_host.serviceSets.system.owner.name', 'relat_host.system.owner.name'])

    def test_blocked_without_system_detail_or_matching_role(self):
        folder = self.write_models()
        (folder / (self.SYSTEM + '.json')).unlink()
        ids_path = self.tmp / 'ids.txt'
        ids_path.write_text(self.HOST + '\n', encoding='utf-8')
        out = str(self.tmp / 'policies.json')
        code, stdout, _stderr = self.run_tool('own-spec', '--rule', 'actual', '--model-dir', str(folder),
                                              '--object-ids', str(ids_path), '--out', out)
        self.assertEqual(code, 2, stdout)
        self.assertIn('缺少系统模型的详情', stdout)
        code, stdout, _stderr, _spec = self.run_actual(None, '--system-roles', 'boss')
        self.assertEqual(code, 2, stdout)
        self.assertIn('boss', stdout)
        self.assertFalse((self.tmp / 'policies.json').exists())

    def test_merge_produces_one_policy_and_needs_a_name(self):
        code, _stdout, _stderr, spec = self.run_actual(None, '--name-prefix', '【E2E】')
        self.assertEqual(code, 0)
        self.assertEqual(len(spec['policies']), 13)
        self.assertEqual(spec['policies'][0]['name'], '【E2E】APP_SYSTEM@ONEMODEL 仅创建者或关系人可操作')
        self.assertEqual(spec['policies'][0]['disable'], False)
        code, stdout, _stderr, _spec = self.run_actual(None, '--merge')
        self.assertEqual(code, 2, stdout)
        self.assertIn('--name', stdout)
        code, stdout, _stderr, spec = self.run_actual(None, '--merge', '--name', '全部模型 仅创建者或关系人可操作', '--disable')
        self.assertEqual(code, 0, stdout)
        self.assertEqual([p['name'] for p in spec['policies']], ['全部模型 仅创建者或关系人可操作'])
        self.assertEqual(len(spec['policies'][0]['statements']), 13 * 2)
        self.assertEqual(spec['policies'][0]['disable'], True)
        self.assertEqual(len({st['resource'] for st in spec['policies'][0]['statements']}), 13)

    def test_default_rule_is_unchanged(self):
        """不加 --rule 时仍是原来的口径：模型全部指向用户的关系。"""
        folder = self.write_models()
        ids_path = self.tmp / 'ids.txt'
        ids_path.write_text('REDIS@ONEMODEL\n', encoding='utf-8')
        out = str(self.tmp / 'policies.json')
        code, stdout, _stderr = self.run_tool('own-spec', '--model-dir', str(folder), '--object-ids', str(ids_path), '--out', out,
                                          '--allow-unresolved')
        self.assertEqual(code, 0, stdout)
        spec = json.loads(Path(out).read_text(encoding='utf-8'))
        self.assertEqual(spec['policies'][0]['name'], 'REDIS@ONEMODEL 仅创建者或关联用户可操作')
        self.assertEqual(self.keys(spec, 'REDIS@ONEMODEL'), ['creator', 'owner.name'])


class ModelsFromExportTests(TmpCase):
    """models-from-export：平台导出的模型定义只含各模型自己定义的关系，继承来的要按父模型补上；用户给了它就以其为准。"""
    SYSTEM, SSET, SVC, HOST = ActualRuleTests.SYSTEM, ActualRuleTests.SSET, ActualRuleTests.SVC, ActualRuleTests.HOST
    REDIS, ARTIFACT, RESOURCE = 'REDIS@ONEMODEL', 'ARTIFACT_INST@ONEMODEL', 'RESOURCE@ONEMODEL'

    @staticmethod
    def _exported(object_id, name, parents=(), rels=()):
        """模拟平台导出里的一个模型：rels = [(对端模型, 本侧关系 id, 对侧关系 id, 显示名)]，各以自己为左端登记。
        平台把同一条关系在两端模型上各登记一次（同一个 relation_id）；对侧没有自己的关系 id 时对侧模型不登记。"""
        relation_list = []
        for far, side, far_side, label in rels:
            relation_id = 'rel_' + '_'.join(sorted([object_id + '.' + side, far + '.' + far_side]))
            relation_list.append({'relation_id': relation_id, 'left_object_id': object_id, 'left_id': side, 'left_name': label,
                                  'right_object_id': far, 'right_id': far_side})
        return {'objectId': object_id, 'name': name, 'isAbstract': False, 'system': '',
                'parentObjectIds': list(parents), 'attrList': [], 'relation_list': relation_list}

    def export_models(self):
        svc, sset, system, host = self.SVC, self.SSET, self.SYSTEM, self.HOST
        return [
            self._exported(system, '系统', rels=[('USER', 'owner', 'ownerAppSystem', '运维负责人'),
                                                ('USER', 'owner_a', 'app_system_a', '负责人A角'),
                                                (sset, 'serviceSets', 'system', '服务集列表')]),
            self._exported(sset, '服务集', rels=[(system, 'system', 'serviceSets', '应用系统'),
                                               (host, 'hosts', '', '主机列表')]),
            self._exported(host, '主机', parents=(self.RESOURCE,), rels=[(sset, 'serviceSets', '', '服务集'),
                                                                      (svc, 'deployedServices', '', '部署服务')]),
            self._exported('USER', '用户', rels=[(system, 'app_system_a', 'owner_a', '负责系统（A角）')]),
            self._exported(self.REDIS, 'Redis', parents=(self.ARTIFACT, self.RESOURCE),
                           rels=[('CLOUD_VPC@ONEMODEL', 'cloudVPC', '', '所属VPC')]),
        ]
    def platform_dir(self, with_resource=True):
        """平台内置模型的详情目录：两个父模型，加部署链上的应用服务、应用"""
        folder = self.tmp / 'platform'
        folder.mkdir(exist_ok=True)
        items = [
            ActualRuleTests._model(self.ARTIFACT, '制品实例', fwd=[('host', self.HOST, '部署主机'), ('deployedServices', self.SVC, '所属应用服务'),
                                                                  ('owner', 'USER', '负责人'), ('CHILD_INST', self.ARTIFACT, '子实例')]),
            ActualRuleTests._model(self.SVC, '服务', fwd=[('serviceSets', self.SSET, '所属服务集'), ('relatedHost', self.HOST, '所属主机')]),
            ActualRuleTests._model(ActualRuleTests.APP, '应用', fwd=[('system', self.SYSTEM, '系统')]),
        ]
        if with_resource:
            items.append(ActualRuleTests._model(self.RESOURCE, '资源', fwd=[('services', self.SVC, '关联服务')]))
        for item in items:
            (folder / (item['data']['objectId'] + '.json')).write_text(json.dumps(item, ensure_ascii=False), encoding='utf-8')
        return folder

    def run_convert(self, *extra, **options):
        export = self.tmp / 'export.json'
        export.write_text(json.dumps(options.get('models', self.export_models()), ensure_ascii=False), encoding='utf-8')
        out, prov = str(self.tmp / 'out'), str(self.tmp / 'provenance.json')
        code, stdout, stderr = self.run_tool('models-from-export', '--export', str(export),
                                             '--platform-dir', str(self.platform_dir(options.get('with_resource', True))),
                                             '--out', out, '--provenance', prov, *extra)
        provenance = json.loads(Path(prov).read_text(encoding='utf-8')) if Path(prov).is_file() else None
        return code, stdout, stderr, out, provenance

    def test_child_gets_own_and_inherited_relations_with_sources(self):
        code, stdout, _stderr, out, provenance = self.run_convert()
        self.assertEqual(code, 0, stdout)
        self.assertEqual(provenance[self.REDIS], OrderedDict([
            ('cloudVPC', ['CLOUD_VPC@ONEMODEL', 'user-own']),
            ('host', [self.HOST, 'inherited:%s' % self.ARTIFACT]),                 # redis.主机：导出里没有，继承自制品实例
            ('deployedServices', [self.SVC, 'inherited:%s' % self.ARTIFACT]),
            ('owner', ['USER', 'inherited:%s' % self.ARTIFACT]),
            ('services', [self.SVC, 'inherited:%s' % self.RESOURCE]),
        ]))
        self.assertNotIn('CHILD_INST', provenance[self.REDIS])                     # 自关系不继承
        doc = json.loads((Path(out) / (self.REDIS + '.json')).read_text(encoding='utf-8'))['data']
        host = [rel for rel in doc['relation_list'] if rel.get('left_id') == 'host'][0]
        self.assertEqual((host['left_object_id'], host.get('isInherit'), host.get('leftInheritObjectId')),
                         (self.REDIS, True, self.ARTIFACT))
        self.assertEqual(doc['parentObjectIds'], [self.ARTIFACT, self.RESOURCE])
        self.assertEqual(provenance[self.SYSTEM]['owner_a'], ['USER', 'user-own'])  # 系统上的负责人角色以导出为准
        self.assertEqual(provenance['USER']['app_system_a'], [self.SYSTEM, 'user-own'])
        self.assertIn('已转换 5 个模型', stdout)
        self.assertIn('从父模型继承 5', stdout)

    def test_platform_chain_models_are_copied_for_hop_checks(self):
        code, stdout, _stderr, out, provenance = self.run_convert()
        self.assertEqual(code, 0, stdout)
        self.assertEqual(provenance[self.SVC]['serviceSets'], [self.SSET, 'platform'])
        self.assertTrue((Path(out) / (self.SVC + '.json')).is_file())
        self.assertFalse((Path(out) / (self.ARTIFACT + '.json')).exists())         # 父模型只用来补继承关系，不放进去
        self.assertEqual(provenance[self.HOST]['serviceSets'], [self.SSET, 'user-own'])
        self.assertIn('核对部署链用，含 --also 指定的）：APPLICATION@ONEMODEL、SERVICE@ONEMODEL', stdout)

    def test_refuses_while_a_platform_parent_detail_is_missing(self):
        code, stdout, _stderr, out, _provenance = self.run_convert(with_resource=False)
        self.assertEqual(code, 2, stdout)
        self.assertIn('缺少 %s 的详情' % self.RESOURCE, stdout)
        self.assertFalse(Path(out).exists())
        code, stdout, _stderr, out, provenance = self.run_convert('--allow-missing', with_resource=False)
        self.assertEqual(code, 0, stdout)
        self.assertIn('没有补继承关系的平台模型：%s' % self.RESOURCE, stdout)
        self.assertNotIn('services', provenance[self.REDIS])

    def test_refuses_bad_export_and_non_empty_output_dir(self):
        export = self.tmp / 'export.json'
        export.write_text('{"data": "not a list"}', encoding='utf-8')
        out = str(self.tmp / 'out')
        code, stdout, _stderr = self.run_tool('models-from-export', '--export', str(export), '--platform-dir', str(self.platform_dir()), '--out', out)
        self.assertEqual(code, 2, stdout)
        self.assertIn('JSON 数组', stdout)
        code, stdout, _stderr = self.run_tool('models-from-export', '--export', str(self.tmp / 'nope.json'),
                                              '--platform-dir', str(self.platform_dir()), '--out', out)
        self.assertEqual(code, 1, stdout)
        Path(out).mkdir()
        (Path(out) / 'OLD@ONEMODEL.json').write_text('{}', encoding='utf-8')
        code, stdout, _stderr, out, _provenance = self.run_convert()
        self.assertEqual(code, 2, stdout)
        self.assertIn('输出目录不是空的', stdout)

    def test_own_spec_actual_uses_the_roles_defined_in_the_export(self):
        """端到端：手头的平台模型上没有负责人 A，但导出里有——生成的关系路径必须带上它。"""
        code, stdout, _stderr, out, _provenance = self.run_convert()
        self.assertEqual(code, 0, stdout)
        spec_path = str(self.tmp / 'policies.json')
        code, stdout, _stderr = self.run_tool('own-spec', '--rule', 'actual',
                                              '--model-dir', out, '--object-ids', str(self.tmp / 'export.json'), '--out', spec_path)
        self.assertEqual(code, 0, stdout)
        spec = json.loads(Path(spec_path).read_text(encoding='utf-8'))
        self.assertEqual(spec['systemRoles'], ['owner', 'owner_a'])
        self.assertEqual(len(spec['policies']), 5)
        redis = ActualRuleTests.keys(spec, self.REDIS)
        for chain in ('host.serviceSets.system', 'deployedServices.serviceSets.system', 'services.serviceSets.system'):
            self.assertIn(chain + '.owner_a.name', redis)
            self.assertIn(chain + '.owner.name', redis)
        self.assertEqual(ActualRuleTests.keys(spec, self.SYSTEM), ['creator', 'owner.name', 'owner_a.name'])
        self.assertEqual(ActualRuleTests.keys(spec, self.HOST), [
            'creator', 'deployedServices.serviceSets.system.owner.name', 'deployedServices.serviceSets.system.owner_a.name',
            'serviceSets.system.owner.name', 'serviceSets.system.owner_a.name',
            'services.serviceSets.system.owner.name', 'services.serviceSets.system.owner_a.name'])

class UnderApplicationTests(TmpCase):
    """own-spec --rule actual --under-application：导出里没有、但挂在应用下的模型（制品、应用服务）经所属应用找系统的负责人角色。"""
    APP, SVC, SYSTEM = ActualRuleTests.APP, ActualRuleTests.SVC, ActualRuleTests.SYSTEM
    ARTIFACT = '_ARTIFACT'

    def platform_dir(self):
        """平台内置模型：应用、服务集、应用服务、制品；应用服务既有指向应用的关系，也有指向服务集的关系"""
        folder = self.tmp / 'platform'
        folder.mkdir(exist_ok=True)
        items = [
            ActualRuleTests._model(self.SYSTEM, '系统', fwd=[('owner', 'USER', '运维负责人'), ('owner_a', 'USER', '负责人A角')]),
            ActualRuleTests._model(self.APP, '应用', fwd=[('system', self.SYSTEM, '系统'), ('services', self.SVC, '应用服务'),
                                                      ('easyopsArtifacts', self.ARTIFACT, 'easyops 制品包')]),
            ActualRuleTests._model(ActualRuleTests.SSET, '服务集', fwd=[('system', self.SYSTEM, '应用系统')]),
            ActualRuleTests._model(self.SVC, '应用服务', fwd=[('application', self.APP, '应用'), ('serviceSets', ActualRuleTests.SSET, '所属服务集')]),
            ActualRuleTests._model(self.ARTIFACT, '制品', fwd=[('apps', self.APP, '关联应用'), ('repository', 'ARTIFACT_REPO@ONEMODEL', '所在仓库')]),
            ActualRuleTests._model(ActualRuleTests.HOST, '主机', fwd=[('serviceSets', ActualRuleTests.SSET, '服务集')]),
        ]
        for item in items:
            (folder / (item['data']['objectId'] + '.json')).write_text(json.dumps(item, ensure_ascii=False), encoding='utf-8')
        return folder

    def run_all(self, under_application, *convert_extra):
        """导出里只有系统、应用；制品和应用服务不在导出里。返回 (规格, 转换输出, own-spec 输出)"""
        export = self.tmp / 'export.json'
        system = ActualRuleTests._model(self.SYSTEM, '系统', fwd=[('owner', 'USER', '运维负责人'), ('owner_a', 'USER', '负责人A角')])['data']
        application = ActualRuleTests._model(self.APP, '应用', fwd=[('system', self.SYSTEM, '系统'), ('services', self.SVC, '应用服务'),
                                                                   ('easyopsArtifacts', self.ARTIFACT, 'easyops 制品包')])['data']
        export.write_text(json.dumps([system, application], ensure_ascii=False), encoding='utf-8')
        out = str(self.tmp / 'models')
        code, stdout, _stderr = self.run_tool('models-from-export', '--export', str(export), '--platform-dir', str(self.platform_dir()),
                                              '--out', out, *convert_extra)
        self.assertEqual(code, 0, stdout)
        spec_path = str(self.tmp / 'policies.json')
        code, own_out, _stderr = self.run_tool('own-spec', '--rule', 'actual', '--model-dir', out, '--object-ids', str(export),
                                               '--under-application', under_application, '--out', spec_path)
        self.assertEqual(code, 0, own_out)
        self.assertTrue((Path(out) / (self.SVC + '.json')).is_file())               # 部署链上的应用服务总会放入
        return json.loads(Path(spec_path).read_text(encoding='utf-8')), stdout, own_out

    def test_also_puts_platform_models_into_the_output(self):
        _spec, stdout, _own_out = self.run_all(self.ARTIFACT, '--also', self.ARTIFACT)
        self.assertIn('--also 指定的）：SERVICE_SET@ONEMODEL、SERVICE@ONEMODEL、HOST、%s' % self.ARTIFACT, stdout)
        self.assertTrue((self.tmp / 'models' / (self.ARTIFACT + '.json')).is_file())

    def test_artifact_and_service_reach_the_system_through_the_application(self):
        spec, _stdout, own_out = self.run_all('%s,%s' % (self.ARTIFACT, self.SVC), '--also', self.ARTIFACT)
        by = {p['statements'][0]['resource']: p for p in spec['policies']}
        self.assertEqual(sorted(by), sorted([self.SYSTEM, self.APP, self.ARTIFACT, self.SVC]))
        self.assertEqual(ActualRuleTests.keys(spec, self.ARTIFACT), ['creator', 'apps.system.owner.name', 'apps.system.owner_a.name'])
        # 只经所属应用；应用服务自己指向服务集的那条关系不在这里使用
        self.assertEqual(ActualRuleTests.keys(spec, self.SVC), ['creator', 'application.system.owner.name', 'application.system.owner_a.name'])
        self.assertIn('cmdb:instance:update', by[self.ARTIFACT]['statements'][0]['actions'])
        self.assertIn('挂在应用下的模型 2 个', own_out)

    def test_merge_and_missing_detail(self):
        spec_path = str(self.tmp / 'merged.json')
        out = str(self.tmp / 'models')
        export = self.tmp / 'export.json'
        export.write_text(json.dumps([ActualRuleTests._model(self.SYSTEM, '系统', fwd=[('owner', 'USER', '运维负责人')])['data'],
                                      ActualRuleTests._model(self.APP, '应用', fwd=[('system', self.SYSTEM, '系统')])['data']],
                                     ensure_ascii=False), encoding='utf-8')
        code, _stdout, _stderr = self.run_tool('models-from-export', '--export', str(export), '--platform-dir', str(self.platform_dir()),
                                               '--out', out, '--also', self.ARTIFACT)
        self.assertEqual(code, 0)
        code, stdout, _stderr = self.run_tool('own-spec', '--rule', 'actual', '--merge', '--name', '全部模型', '--model-dir', out,
                                              '--object-ids', str(export), '--under-application', '%s,GHOST@ONEMODEL' % self.ARTIFACT,
                                              '--out', spec_path)
        self.assertEqual(code, 0, stdout)
        spec = json.loads(Path(spec_path).read_text(encoding='utf-8'))
        self.assertEqual([p['name'] for p in spec['policies']], ['全部模型'])
        resources = {st['resource'] for st in spec['policies'][0]['statements']}
        self.assertEqual(sorted(resources), sorted([self.SYSTEM, self.APP, self.ARTIFACT]))
        self.assertIn('没有详情文件、未生成 1 个：GHOST@ONEMODEL', stdout)       # 清单和平台目录里都没有的模型如实说明

    def test_blocked_when_the_application_has_no_way_to_the_system(self):
        folder = self.platform_dir()
        (folder / (self.APP + '.json')).write_text(json.dumps(ActualRuleTests._model(self.APP, '应用', fwd=[]), ensure_ascii=False), encoding='utf-8')
        export = self.tmp / 'export.json'
        export.write_text(json.dumps([ActualRuleTests._model(self.APP, '应用', fwd=[])['data'],
                                      ActualRuleTests._model(self.ARTIFACT, '制品', fwd=[('apps', self.APP, '关联应用')])['data']],
                                     ensure_ascii=False), encoding='utf-8')
        out, spec_path = str(self.tmp / 'models'), str(self.tmp / 'policies.json')
        code, _stdout, _stderr = self.run_tool('models-from-export', '--export', str(export), '--platform-dir', str(folder), '--out', out)
        self.assertEqual(code, 0)
        code, stdout, _stderr = self.run_tool('own-spec', '--rule', 'actual', '--model-dir', out, '--object-ids', str(export),
                                              '--under-application', self.ARTIFACT, '--out', spec_path)
        self.assertEqual(code, 2, stdout)
        self.assertIn('应用（%s）的详情缺失或它没有指向系统的关系' % self.APP, stdout)
        self.assertFalse(Path(spec_path).exists())

class CommandLineTests(TmpCase):
    def inputs(self):
        return ['--spec', self.write_json('policies.json', {'policies': [
            policy('甲', user_groups=['服务保障科'],
                   statements=[{'resource': 'SWITCH@ONEMODEL', 'level': 'read_only'}])]}),
                '--catalog', self.write_ndjson('actions.ndjson', catalog_rows()),
                '--groups', self.write_ndjson('groups.ndjson', GROUPS),
                '--roles', self.write_ndjson('roles.ndjson', ROLES)]

    def test_check_writes_nothing(self):
        code, stdout, stderr = self.run_tool('check', *self.inputs())
        self.assertEqual(code, tool.EXIT_OK, stderr)
        self.assertEqual(stdout.splitlines()[0], '== 校验结果：通过 ==')
        self.assertIn('[W] 资源 SWITCH@ONEMODEL：5 个动作的新策略没有', stdout)
        self.assertIn('== 影响提示（导入后现网权限的变化）==', stdout)
        self.assertIn('  [I] 资源 SWITCH@ONEMODEL（5 个动作改由策略判定）：', stdout)
        self.assertIn('== 策略解读 ==', stdout)
        self.assertIn('生效主体：用户组 服务保障科', stdout)
        self.assertLess(stdout.index('== 校验结果'), stdout.index('== 影响提示'))
        self.assertLess(stdout.index('== 影响提示'), stdout.index('== 策略解读'))
        self.assertEqual(self.file_names(), ['actions.ndjson', 'groups.ndjson', 'policies.json', 'roles.ndjson'])

    def test_build_outputs(self):
        xlsx = str(self.tmp / '权限策略_ABAC策略实例_1.0.0.xlsx')
        inst_json = str(self.tmp / 'instances.json')
        validate_dir = str(self.tmp / 'bodies')
        code, stdout, stderr = self.run_tool(
            'build', *self.inputs(), '--xlsx', xlsx, '--instances', inst_json, '--validate-dir', validate_dir)
        self.assertEqual(code, tool.EXIT_OK, stderr)
        self.assertIn('Excel    ：%s（1 条策略，5 行数据' % xlsx, stdout)
        self.assertIn('实例 JSON：%s（keys=[name]，按策略名 upsert；role / user_group 为实例 id' % inst_json, stdout)
        self.assertTrue(Path(xlsx).is_file())
        payload = json.loads(Path(inst_json).read_text(encoding='utf-8'), object_pairs_hook=OrderedDict)
        self.assertEqual(list(payload.keys()), ['keys', 'datas'])
        self.assertEqual(payload['keys'], ['name'])
        self.assertEqual(payload['datas'][0]['name'], '甲')
        self.assertEqual(payload['datas'][0]['user_group'], ['65eb84fe485ed'])
        self.assertNotIn('_group_names', payload['datas'][0])
        body_path = Path(validate_dir) / 'policy_01_validate.json'
        body = json.loads(body_path.read_text(encoding='utf-8'), object_pairs_hook=OrderedDict)
        self.assertEqual(list(body.keys()), ['statement'])
        self.assertIn("- resource: 'SWITCH@ONEMODEL'", body['statement'])
        self.assertIn("  filters: '[{}]'", body['statement'])
        self.assertIn('    - id: \'cmdb:instance:export\'', body['statement'])
        self.assertIn('policy_01_validate.json → 策略「甲」', stdout)
        try:
            import yaml
        except ImportError:
            yaml = None
        if yaml is not None:
            # 实例级动作与模型级的导出动作 资源/模块/条件都相同，归成一组（平台 CreatPolicyV2 的分组键不含资源类型）
            groups = yaml.safe_load(body['statement'])
            self.assertEqual([(g['resource'], g['systemModule'], g['filters'], g['extraFilterType']) for g in groups],
                             [('SWITCH@ONEMODEL', 'CMDB:instance', '[{}]', 'all')])
            self.assertEqual([a['id'] for a in groups[0]['actions']], [
                'cmdb:instance:access', 'cmdb:instance:apply', 'cmdb:instance:list', 'cmdb:instance:operate',
                'cmdb:instance:export'])

    def test_build_without_binding_catalogs_notes_missing_relations(self):
        args = ['--spec', self.write_json('p.json', {'policies': [policy(user_groups=['服务保障科'])]}),
                '--catalog', self.write_ndjson('a.ndjson', catalog_rows())]
        inst_json = str(self.tmp / 'instances.json')
        code, stdout, stderr = self.run_tool('build', *args, '--xlsx', str(self.tmp / 'o.xlsx'), '--instances', inst_json)
        self.assertEqual(code, tool.EXIT_OK, stderr)
        self.assertIn('没解析成实例 id 的绑定不在这份 JSON 里', stdout)
        self.assertNotIn('user_group', json.loads(Path(inst_json).read_text(encoding='utf-8'))['datas'][0])
        self.assertEqual(snapshot(str(self.tmp / 'o.xlsx'))['cells']['U3'], '服务保障科')

    def test_build_overwrites_existing_output_only_after_validation(self):
        xlsx = self.tmp / 'out.xlsx'
        xlsx.write_bytes(b'old')
        args = ['--spec', self.write_json('bad.json', {'policies': [policy(statements=[{'resource': 'HOST', 'level': 'nope'}])]}),
                '--catalog', self.write_ndjson('a.ndjson', catalog_rows())]
        before = self.file_names()
        code, stdout, stderr = self.run_tool('build', *args, '--xlsx', str(xlsx), '--instances', str(self.tmp / 'never.json'))
        self.assertEqual(code, tool.EXIT_INVALID)
        self.assertIn('== 校验结果：不通过，1 个错误 ==', stdout)
        self.assertIn('[E] 策略「p1」 规则#1：level「nope」不存在，可选 read_only / operate / all', stdout)
        self.assertIn('[build] 校验不通过，未写任何文件', stderr)
        self.assertEqual(self.file_names(), before)
        self.assertEqual(xlsx.read_bytes(), b'old')

    def test_existing_names_via_file(self):
        spec = self.write_json('p.json', {'policies': [policy(name='策略管理默认策略')]})
        catalog = self.write_ndjson('a.ndjson', catalog_rows())
        existing = self.write_ndjson('e.ndjson', [{'name': '策略管理默认策略', 'instanceId': '6536d8f853fbd'}])
        code, stdout, _ = self.run_tool('check', '--spec', spec, '--catalog', catalog, '--existing', existing)
        self.assertEqual(code, tool.EXIT_INVALID)
        self.assertIn('[E] 策略「策略管理默认策略」：与现网已有策略同名', stdout)
        self.assertNotIn('== 影响提示', stdout)
        self.assertNotIn('== 策略解读', stdout)
        code, stdout, _ = self.run_tool('check', '--spec', spec, '--catalog', catalog, '--existing', existing,
                                        '--allow-overwrite')
        self.assertEqual(code, tool.EXIT_OK)
        self.assertIn('[W] 策略「策略管理默认策略」：与现网已有策略同名，导入会覆盖对方（已加 --allow-overwrite）', stdout)

    def test_catalog_files_are_merged_and_meta_line_skipped(self):
        rows = catalog_rows()
        first = self.tmp / 'c1.ndjson'
        first.write_text('{"_meta":{"total":2}}\n' + json.dumps(rows[0]) + '\n\n', encoding='utf-8')
        second = self.write_ndjson('c2.ndjson', rows[1:])
        code, stdout, _ = self.run_tool('check', '--spec', self.write_json('p.json', {'policies': [policy()]}),
                                        '--catalog', str(first), '--catalog', second)
        self.assertEqual(code, tool.EXIT_OK, stdout)
        self.assertNotIn('未提供权限点目录', stdout)
        code, stdout, _ = self.run_tool('check', '--spec', self.write_json('p.json', {
            'policies': [policy(statements=[{'resource': 'HOST', 'level': 'all'}])]}), '--catalog', second)
        self.assertEqual(code, tool.EXIT_INVALID)
        self.assertIn('[E] 策略「p1」 规则#1：动作「cmdb:instance:create」不在权限点目录里', stdout)

    def test_parse_and_headers(self):
        code, stdout, stderr = self.run_tool('parse', '--xlsx', str(GOLDEN_EXPORT),
                                             '--instances', str(self.tmp / 'parsed.json'))
        self.assertEqual(code, tool.EXIT_OK, stderr)
        lines = [json.loads(line, object_pairs_hook=OrderedDict) for line in stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['role'], ['系统管理员'])
        self.assertIn('[parse] 共读回 1 条策略（关系列为对端显示名）', stderr)
        self.assertIn('[parse] 已写入', stderr)
        self.assertTrue((self.tmp / 'parsed.json').is_file())
        code, stdout, _ = self.run_tool('headers', '--xlsx', str(GOLDEN_EXPORT))
        self.assertEqual(code, tool.EXIT_OK)
        self.assertEqual(stdout.splitlines()[:3], ['列  1 | 策略名 | ', '列  2 | 策略类型 | ', '列  3 | 判定效果 | '])
        self.assertIn('列 21 | user_group | 组名称', stdout)

    def test_explain_requires_exactly_one_input(self):
        spec = self.write_json('p.json', {'policies': [policy()]})
        code, _, err = self.run_tool('explain')
        self.assertEqual(code, tool.EXIT_ERROR)
        self.assertIn('三选一（当前：无）', err)
        code, _, err = self.run_tool('explain', '--spec', spec, '--xlsx', str(GOLDEN_EXPORT))
        self.assertEqual(code, tool.EXIT_ERROR)
        self.assertIn('三选一（当前：spec, xlsx）', err)
        code, stdout, _ = self.run_tool('explain', '--spec', spec)
        self.assertEqual(code, tool.EXIT_OK)
        self.assertIn('== 校验结果：通过 ==', stdout)
        self.assertIn('共 1 条策略（来自规格：', stdout)
        code, stdout, _ = self.run_tool('explain', '--xlsx', str(GOLDEN_EXPORT))
        self.assertEqual(code, tool.EXIT_OK)
        self.assertIn('策略 1：「策略管理默认策略」', stdout)
        self.assertIn('生效主体：角色 系统管理员', stdout)
        self.assertIn('对 PERMISSION_POLICY@ONEMODEL：permission:policy:create、permission:policy:access、'
                      'permission:policy:list、permission:policy:update、permission:policy:delete', stdout)
        self.assertIn('规则合计 5 条（Excel 里一条规则一行）', stdout)
        code, stdout, _ = self.run_tool('explain', '--instances', self.write_json('i.json', {
            'keys': ['name'], 'datas': [{'name': 'x', 'effect': 'allow', 'statement': []}]}))
        self.assertEqual(code, tool.EXIT_OK)
        self.assertIn('策略 1：「x」', stdout)
        bad = self.write_json('bad.json', {'policies': [policy(effect='maybe')]})
        code, _, _ = self.run_tool('explain', '--spec', bad)
        self.assertEqual(code, tool.EXIT_INVALID)

    def test_usage_and_io_errors(self):
        code, stdout, _ = self.run_tool()
        self.assertEqual(code, tool.EXIT_ERROR)
        self.assertIn('usage: abac_policy_tool', stdout)
        self.assertIn('abac_policy_tool [-h] [--version] <子命令> ...', stdout)
        code, _, err = self.run_tool('check', '--spec', str(self.tmp / 'missing.json'))
        self.assertEqual(code, tool.EXIT_ERROR)
        self.assertIn('[main] check 失败', err)
        self.assertIn('Traceback', err)
        broken = self.tmp / 'broken.ndjson'
        broken.write_text('{"id": "a"}\nnot json\n', encoding='utf-8')
        code, _, err = self.run_tool('check', '--spec', self.write_json('p.json', {'policies': [policy()]}),
                                     '--catalog', str(broken))
        self.assertEqual(code, tool.EXIT_ERROR)
        self.assertIn('broken.ndjson 第 2 行不是合法 JSON', err)
        code, _, err = self.run_tool('parse', '--xlsx', str(self.tmp / 'missing.xlsx'))
        self.assertEqual(code, tool.EXIT_ERROR)
        self.assertIn('[main] parse 失败', err)

    def test_help_and_version(self):
        for args in (['--help'], ['-h'], ['check', '--help'], ['build', '--help'], ['parse', '--help'],
                     ['explain', '--help'], ['headers', '--help'], ['--version']):
            with self.subTest(args=args):
                proc = subprocess.run([sys.executable, '-B', str(SOURCE)] + args, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, universal_newlines=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn('abac_policy_tool', proc.stdout)
        proc = subprocess.run([sys.executable, '-B', str(SOURCE), '--help'], stdout=subprocess.PIPE, universal_newlines=True)
        for expected in ('策略规格 JSON（--spec）', '{{.Session.Identity}}', '权限档位', '退出码', '安全提示',
                         '示例:', '--validate-dir', '--allow-overwrite', 'headers'):
            self.assertIn(expected, proc.stdout)
        build_help = ' '.join(subprocess.run(
            [sys.executable, '-B', str(SOURCE), 'build', '--help'], stdout=subprocess.PIPE,
            universal_newlines=True).stdout.split())
        self.assertIn('退出码：0 成功；2 校验不通过（不写任何文件）；1 读写错误', build_help)
        self.assertIn('--xlsx OUT.xlsx', build_help)
        proc = subprocess.run([sys.executable, '-B', str(SOURCE), '--version'], stdout=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(proc.stdout.strip(), 'abac_policy_tool %s' % tool.TOOL_VERSION)


if __name__ == '__main__':
    unittest.main()
