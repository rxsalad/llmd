# amd-gpu-dashboard.json 注释版

> **原始文件**：`amd-gpu-dashboard.json`（干净、直接 apply 用——JSON 不允许 // 注释，
> 加了 Grafana 会解析失败）。
> **本文件**：完整拷贝 + 行内 `//` 注释，便于查看/学习。两者字段一一对应。
> 面板消费链路原理见 kube-prometheus-stack.md §12.1；应用命令见文末。

## 完整 JSON（带注释版——拷贝粘贴时删掉 // 行才是合法 JSON）

```jsonc
{
 "uid": "amd-gpu-mi325x",              // 全局唯一 ID：URL(/d/amd-gpu-mi325x) 和 API 引用都用它；
                                       // 与 ConfigMap 名（amd-gpu-dashboard）无关；改 uid=另起炉灶
 "title": "AMD GPU (MI325X) Exporter Dashboard",
 "tags": ["amd", "gpu", "llm-d"],      // UI 检索用（sidecar 发现靠 ConfigMap 的 grafana_dashboard 标签，不是这个）
 "timezone": "",
 "schemaVersion": 39,                  // 39=本集群 Grafana 原生格式，免自动迁移
 "version": 1,                         // 手动维护的面板不自动递增
 "refresh": "30s",                     // 自动刷新：两次刷新含 2 个抓取采样点（名册 15s）——
                                       // rate/increase 类查询才不空（§4.1"间隔即分辨率"）
 "time": {"from": "now-3h", "to": "now"},   // 默认时间窗
 "templating": {                       // 对应 UI 的 Variables 设置页
  "list": [                            // ★ 变量定义数组：每个元素=面板上的一个下拉变量，
                                       //   顺序即下拉框从左到右的排列；变量可级联
                                       //   （后一个的 query 引用前一个，如 llm-d 官方面板的
                                       //   namespace→pod 逐级过滤）——本面板只有 1 个
   {
    "name": "node",                    // 变量名——panel 的 expr 里用 $node 引用
    "label": "节点",                  // 下拉框显示名
    "type": "query",                   // 选项来自一次 PromQL（另两类：custom 手写 / interval 时间粒度）
    "datasource": {"type": "prometheus", "uid": "prometheus"},   // ★ 硬写 uid——
                                       //   写占位符 ${DS_PROMETHEUS} 就是"数据源悬空"坑（§9.1 坑①）
    "query": "label_values(amd_gpu_gfx_activity, hostname)",
                                       // ★ hostname 是 exporter 每行指标里真实存在的 key
                                       //   （96 个指标族全带，值=节点名）——不是查询造出来的：
                                       //   exporter 生成指标文本时写入 → Prometheus 抓取解析
                                       //   → 存进【序列的标签集】（样本值本身不带，共享序列级标签）
                                       //   → 这条查询才有东西可抽。
                                       //   ★ 必须绑指标名：在指定指标的序列集合里抽 hostname
                                       //   去重；老写法 label_values(hostname) 新版失效（DCGM 坑③）。
                                       //   注意：不是所有指标都有此标签——up（Prometheus 自记的
                                       //   target 存活）带的是 instance/pod，没有 hostname
    "refresh": 2,                      // 变量查询的重跑时机：0=从不、1=面板加载时、
                                       // 2=时间窗变化时（本面板）——注意面板的 30s 自动
                                       // 刷新不重跑变量查询，选项在窗变化前是缓存的
    "includeAll": true,                // 提供 "All" 选项
    "multi": true,                     // 可多选
    "current": {"selected": true, "text": ["All"], "value": ["$__all"]},
                                       // ★ 必须有默认选中——否则下拉空、面板无数据（DCGM 坑③后半）
    "allValue": ".*"                   // 选 All 时 $node 替换为 .*——配合 panel 里 =~ 正则匹配全部
   }
  ]
 },
 "panels": [
  {
   "id": 1,
   "title": "GPU 利用率 (GFX Activity)",
   "type": "timeseries",               // 时序折线图（另常用 stat 单值 / gauge 仪表）
   "datasource": {"type": "prometheus", "uid": "prometheus"},
   "gridPos": {"h": 8, "w": 8, "x": 0, "y": 0},
                                       // 24 列网格：w=8 即 1/3 行；三列一排 x=0/8/16；y 每行 +8
   "fieldConfig": {
    "defaults": {"unit": "percent"},   // Y 轴单位——决定 0.83 显示成 83%
    "overrides": []                    // 个别序列覆盖（如某条线画右轴）
   },
   "options": {
    "legend": {"displayMode": "list", "placement": "bottom"},
    "tooltip": {"mode": "multi"}       // 悬停时多条线对齐显示
   },
   "targets": [
    {
     "refId": "A",                     // 查询编号（多 target 时 A/B/C…）
     "expr": "amd_gpu_gfx_activity{hostname=~\"$node\"}",
                                       // 裸 gauge 指标直接画；=~ 正则匹配是为了接住 All(.*)
     "legendFormat": "{{hostname}} · GPU{{gpu_id}}"
                                       // {{xxx}} 引用序列标签（§5.1b）——
                                       // 序列没这个标签就显示字面量
    }
   ]
  },
  {
   "id": 2,
   "title": "显存 已用/总量 (VRAM)",
   "type": "timeseries",
   "datasource": {"type": "prometheus", "uid": "prometheus"},
   "gridPos": {"h": 8, "w": 8, "x": 8, "y": 0},
   "fieldConfig": {"defaults": {"unit": "bytes"}, "overrides": []},
   "options": {"legend": {"displayMode": "list", "placement": "bottom"},
               "tooltip": {"mode": "multi"}},
   "targets": [
    {
     "refId": "A",
     "expr": "amd_gpu_used_vram{hostname=~\"$node\"}",
     "legendFormat": "{{hostname}} 已用"      // 双 target 范式：一图两线不同来源。
    },                                         // 图例必须分开硬写——早期同名图例分不清
    {                                          // 谁是谁（踩坑修复）
     "refId": "B",
     "expr": "amd_gpu_total_vram{hostname=~\"$node\"}",   // 平直参考线（256GB）
     "legendFormat": "{{hostname}} 总量"
    }
   ]
  },
  {
   "id": 3,
   "title": "功耗 (Package Power)",
   "type": "timeseries",
   "datasource": {"type": "prometheus", "uid": "prometheus"},
   "gridPos": {"h": 8, "w": 8, "x": 16, "y": 0},
   "fieldConfig": {"defaults": {"unit": "watt"}, "overrides": []},
   "options": {"legend": {"displayMode": "list", "placement": "bottom"},
               "tooltip": {"mode": "multi"}},
   "targets": [
    {"refId": "A", "expr": "amd_gpu_package_power{hostname=~\"$node\"}",
     "legendFormat": "{{hostname}} · GPU{{gpu_id}}"}
   ]                                             // 整卡封装功耗（SoC 总功耗）
  },
  {
   "id": 4,
   "title": "温度 (Junction / Memory)",
   "type": "timeseries",
   "datasource": {"type": "prometheus", "uid": "prometheus"},
   "gridPos": {"h": 8, "w": 8, "x": 0, "y": 8},
   "fieldConfig": {"defaults": {"unit": "celsius"}, "overrides": []},
   "options": {"legend": {"displayMode": "list", "placement": "bottom"},
               "tooltip": {"mode": "multi"}},
   "targets": [
    {"refId": "A",
     "expr": "amd_gpu_junction_temperature{hostname=~\"$node\"}",
     "legendFormat": "{{hostname}} 结温(hotspot)"},
                                                  // 结温=芯片最热点，永远最高——AMD 第一告警指标
    {"refId": "B",
     "expr": "amd_gpu_memory_temperature{hostname=~\"$node\"}",
     "legendFormat": "{{hostname}} 显存(HBM)"}    // HBM 温度；两线差距大=散热压力
   ]
  },
  {
   "id": 5,
   "title": "时钟 (System Clock，8 时钟域取最大)",
   "type": "timeseries",
   "datasource": {"type": "prometheus", "uid": "prometheus"},
   "gridPos": {"h": 8, "w": 8, "x": 8, "y": 8},
   "fieldConfig": {"defaults": {"unit": "MHz"}, "overrides": []},
   "options": {"legend": {"displayMode": "list", "placement": "bottom"},
               "tooltip": {"mode": "multi"}},
   "targets": [
    {"refId": "A",
     "expr": "max by (hostname, gpu_id) (amd_gpu_clock{hostname=~\"$node\",clock_type=\"system\"})",
                                       // 聚合表达式（踩坑修复）：MI325X 的 system clock 有 8 个
                                       // 时钟域（clock_index 0-7，双 die×4 XCD）各吐一条序列——
                                       // 不聚合=8 条同名线。max 取代表值；
                                       // 想看逐域：改回原式+图例加 {{clock_index}}
     "legendFormat": "{{hostname}} · GPU{{gpu_id}}"}
   ]
  },
  {
   "id": 6,
   "title": "ECC 不可纠正错误 (增量)",
   "type": "timeseries",
   "datasource": {"type": "prometheus", "uid": "prometheus"},
   "gridPos": {"h": 8, "w": 8, "x": 16, "y": 8},
   "fieldConfig": {"defaults": {"unit": "short"}, "overrides": []},
   "options": {"legend": {"displayMode": "list", "placement": "bottom"},
               "tooltip": {"mode": "multi"}},
   "targets": [
    {"refId": "A",
     "expr": "increase(amd_gpu_ecc_uncorrect_total{hostname=~\"$node\"}[1h])",
                                       // counter 型不能直接画（只增不减的锯齿）——
                                       // increase 换算"1h 内涨了多少"；range 查询要跨
                                       // 采样点（§4.1 细节4）
     "legendFormat": "{{hostname}} · GPU{{gpu_id}}"}
   ]
  },
  {
   "id": 7,
   "title": "按 Pod 的显存占用",
   "type": "timeseries",
   "datasource": {"type": "prometheus", "uid": "prometheus"},
   "gridPos": {"h": 8, "w": 8, "x": 0, "y": 16},
   "fieldConfig": {"defaults": {"unit": "bytes"}, "overrides": []},
   "options": {"legend": {"displayMode": "list", "placement": "bottom"},
               "tooltip": {"mode": "multi"}},
   "targets": [
    {"refId": "A",
     "expr": "amd_gpu_used_vram{hostname=~\"$node\",pod!=\"\"}",
                                       // per-pod 归属用法：AMD exporter 原生自带 pod/namespace
                                       // 标签（§5.2 对照，比 DCGM 经 cgroup 翻译直接）；
                                       // pod!="" 只留有归属的序列（空闲 GPU 无归属标签）
     "legendFormat": "{{namespace}}/{{pod}}"}
                                       // 图例直接用 pod 标签——回答"哪个 Pod 占多少显存"
   ]
  },
  {
   "id": 8,
   "title": "UMC (显存带宽) 活动",
   "type": "timeseries",
   "datasource": {"type": "prometheus", "uid": "prometheus"},
   "gridPos": {"h": 8, "w": 8, "x": 8, "y": 16},
   "fieldConfig": {"defaults": {"unit": "percent"}, "overrides": []},
   "options": {"legend": {"displayMode": "list", "placement": "bottom"},
               "tooltip": {"mode": "multi"}},
   "targets": [
    {"refId": "A", "expr": "amd_gpu_umc_activity{hostname=~\"$node\"}",
                                       // UMC=显存控制器活动，近似显存带宽利用率
     "legendFormat": "{{hostname}} · GPU{{gpu_id}}"}
   ]
  }
 ]
}
```

## 三种 target 形态的规律（从上面提炼）

1. **裸指标 + label 过滤**（panel 1/3/8）——gauge 型，抓来就画
2. **多 target 并列**（panel 2/4）——一图多线且来源不同；refId 各一个；图例必须可区分
3. **聚合/函数加工**（panel 5/6）——`max by` 降维度、`increase` counter→增量；
   **加工发生在查询时**（§7"不物化"）——每次刷新重算

## 应用命令（原始 JSON 才是 apply 的对象）

```bash
kubectl create configmap amd-gpu-dashboard \
  --from-file=amd-gpu-dashboard.json=monitoring/dashboards/amd-gpu-dashboard.json \
  -n monitoring --dry-run=client -o yaml | \
  kubectl label --local -f - grafana_dashboard=1 --dry-run=client -o yaml | \
  kubectl apply -f -
# 卸载 = kubectl delete cm amd-gpu-dashboard -n monitoring
```
