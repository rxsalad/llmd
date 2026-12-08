#!/usr/bin/env python3
"""
patch-datasource.py —— grafana.com 风格 dashboard 的 ConfigMap 适配器

背景：grafana.com / 官方仓库下载的 dashboard JSON 默认面向 UI Import——带
__inputs: DS_PROMETHEUS、面板与变量引用 ${DS_PROMETHEUS}。经 ConfigMap +
sidecar 加载时这些占位符**不会被解析** → 数据源悬空 → 面板报
"DS_PROMETHEUS not found" / No data / 变量下拉空。

本适配器一次性完成全部修复（**安装前跑，装完即好，无需二次补丁**）：
  1. 删除 __inputs（UI Import 专用机制）
  2. 递归替换所有 ${DS_PROMETHEUS} 数据源引用 → 硬写 {"type":"prometheus","uid":<DS_UID>}
     ——覆盖 panels / targets / templating 变量定义三层（漏一层就是坑：变量下拉空）
  3. 移除孤儿模板变量 DS_PROMETHEUS（面板已硬绑定，它成了死下拉）
  4. 所有查询型变量补默认 All（allValue=.*）——未选中时查询不会渲染成空匹配

用法：
  python3 patch-datasource.py <src_dir> <out_dir> [DS_UID，默认 prometheus]
配套：load-dashboards.sh 用本适配器 + ConfigMap 注入组成一条安装命令。
"""
import json
import sys
from pathlib import Path


def patch_file(path: Path, ds_uid: str) -> dict:
    d = json.load(open(path))
    d.pop('__inputs', None)
    ds = {"type": "prometheus", "uid": ds_uid}
    n = 0

    def fix(node):
        nonlocal n
        if isinstance(node, dict):
            for k, v in node.items():
                if k == 'datasource' and 'DS_PROMETHEUS' in str(v):
                    node[k] = ds
                    n += 1
                else:
                    fix(v)
        elif isinstance(node, list):
            for x in node:
                fix(x)

    fix(d)                                      # ①② 递归替换（含变量定义层）
    lst = d.get('templating', {}).get('list', [])
    before = len(lst)
    d['templating']['list'] = [v for v in lst if v.get('name') != 'DS_PROMETHEUS']  # ③
    removed = before - len(d['templating']['list'])
    for v in d['templating']['list']:           # ④ 变量默认 All
        v['includeAll'] = True
        v['allValue'] = '.*'
        if not v.get('current'):
            v['current'] = {'selected': True, 'text': ['All'], 'value': ['$__all']}
    out = Path(sys.argv[2]) / path.name
    json.dump(d, open(out, 'w'), indent=1)
    return {'refs': n, 'orphan_vars': removed, 'vars': len(d['templating']['list'])}


def main():
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    ds_uid = sys.argv[3] if len(sys.argv) > 3 else 'prometheus'
    out.mkdir(parents=True, exist_ok=True)
    total = 0
    for f in sorted(src.glob('*.json')):
        r = patch_file(f, ds_uid)
        total += r['refs']
        print(f"{f.name[:34]:36} 数据源 {r['refs']:3} 处 | 孤儿变量 {r['orphan_vars']} | 变量 {r['vars']}")
    print(f'—— 适配完成：{total} 处数据源硬写 uid={ds_uid}，输出在 {out}')


if __name__ == '__main__':
    main()
