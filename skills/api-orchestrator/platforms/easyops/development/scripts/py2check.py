#!/usr/bin/env python3
"""py2 兼容性静态检查（本机无 python2 解释器时的替代手段；最终仍以 agent 真实 py2 环境执行为准）。

用法: py2check.py <file.py> [<file.py> ...]

检查项:
  1. Python 3 可编译（单独执行、看真实退出码）
  2. lib2to3 可解析 —— 其文法是 py2 风格，f-string、变量注解、walrus 等 py3 专有语法会解析失败
  3. 禁用/高危写法扫描：raise ... from、nonlocal、print 带 kwargs、async/await、yield from、
     参数与返回注解、match 语句、from __future__ import（平台在脚本头注入变量后它不在首行，会 SyntaxError）
  4. 非 ASCII 且无 u 前缀的【非 docstring】字符串字面量
     （py2 下裸中文 str 与 unicode 拼接会在 ''.join 处 UnicodeDecodeError；docstring 不参与拼接，豁免）
  5. py3 才有的标准库模块的顶层 import 粗查

退出码: 0=全部通过；1=有问题（逐条打印）。
"""
import ast
import io
import re
import sys
import tokenize
import warnings

warnings.simplefilter('ignore')

BANNED = [
    (r'\bf["\']', 'f-string'),
    (r'\braise\b[^\n]*\bfrom\b', 'raise ... from'),
    (r'\bnonlocal\b', 'nonlocal'),
    (r'\bprint\s*\([^\)]*\b(end|file|sep|flush)\s*=', 'print 带 kwargs'),
    (r'\basync\s+def\b|\bawait\b', 'async/await'),
    (r'\byield\s+from\b', 'yield from'),
    (r'\bfrom\s+__future__', 'from __future__（平台注入 header 后不在首行，会 SyntaxError）'),
    (r'\bmatch\s+[\w\(\[\'"]+.*:\s*(#.*)?$', 'match 语句'),
    (r':=', 'walrus 运算符（粗查，字符串内命中可忽略）'),
]
PY3_ONLY_MODULES = ('secrets', 'dataclasses', 'pathlib', 'typing', 'enum', 'http', 'urllib.request',
                    'concurrent.futures', 'statistics', 'zoneinfo', 'importlib.resources')


def docstring_lines(tree):
    found = set()

    def visit(node):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, 'body', [])
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], 'value', None), ast.Constant) \
                    and isinstance(body[0].value.value, str):
                found.add(body[0].lineno)
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return found


def check(path):
    bad = []
    src = open(path, encoding='utf-8').read()
    try:
        tree = ast.parse(src, path)
    except SyntaxError as error:
        return ['py3 编译失败: %s' % error]
    try:
        from lib2to3 import refactor
        refactor.RefactoringTool([]).refactor_string(src if src.endswith('\n') else src + '\n', name=path)
    except Exception as error:
        bad.append('lib2to3 解析失败（可能是 py3 专有语法）: %s' % str(e_short(error)))
    code_lines = src.split('\n')
    for pattern, why in BANNED:
        for match in re.finditer(pattern, src, re.M):
            line_no = src.count('\n', 0, match.start()) + 1
            bad.append('第 %d 行 疑似 %s: %s' % (line_no, why, code_lines[line_no - 1].strip()[:120]))
    for node in ast.walk(tree):
        args = getattr(node, 'args', None)
        if args is not None and any(a.annotation is not None for a in
                                    list(getattr(args, 'args', [])) + list(getattr(args, 'kwonlyargs', []))
                                    + ([args.vararg] if getattr(args, 'vararg', None) else [])
                                    + ([args.kwarg] if getattr(args, 'kwarg', None) else [])):
            bad.append('第 %d 行 参数注解（py3 专有）: %s' % (node.lineno, code_lines[node.lineno - 1].strip()[:100]))
        if getattr(node, 'returns', None) is not None:
            bad.append('第 %d 行 返回注解（py3 专有）' % node.lineno)
        if isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
            bad.append('第 %d 行 %s（py3 专有）' % (node.lineno, '变量注解' if isinstance(node, ast.AnnAssign) else 'walrus'))
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in PY3_ONLY_MODULES:
                    bad.append('第 %d 行 import %s（py2 无此模块/此路径）' % (node.lineno, alias.name))
        if isinstance(node, ast.ImportFrom) and node.module in PY3_ONLY_MODULES and node.level == 0:
            bad.append('第 %d 行 from %s import（py2 无此模块/此路径）' % (node.lineno, node.module))
    docs = docstring_lines(tree)
    seen = set()
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type != tokenize.STRING or tok.start[0] in docs:
            continue
        text = tok.string
        if not any(ord(ch) > 127 for ch in text):
            continue
        prefix = re.match(r'^[A-Za-z]*', text).group(0)
        if 'u' not in prefix.lower() and (tok.start[0], tok.start[1]) not in seen:
            seen.add((tok.start[0], tok.start[1]))
            bad.append('第 %d 行 非 ASCII 字面量缺 u 前缀: %s' % (tok.start[0], text[:80]))
    return bad


def e_short(error):
    text = str(error)
    return text if len(text) <= 300 else text[:300] + '…'


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    failed = 0
    for path in argv[1:]:
        problems = check(path)
        if problems:
            failed += 1
            print('✗ %s' % path)
            for item in problems:
                print('   - %s' % item)
        else:
            print('✓ %s 通过 py2 兼容性静态检查' % path)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
