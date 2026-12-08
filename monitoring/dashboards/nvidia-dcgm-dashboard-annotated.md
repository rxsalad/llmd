# nvidia-dcgm-dashboard.json 注释版

> **原始文件**：`nvidia-dcgm-dashboard.json`（干净、直接 apply 用——JSON 不允许 // 注释）。
> **本文件**：拷贝 + 行内 `//` 注释。来源：grafana.com ID 12239 + 四项适配修复
>（monitoring.md §8.3/8.5：datasource 硬写 uid、变量绑指标、节点变量、默认值）。
> 消费链路/target/占位符原理见 kube-prometheus-stack.md §12。

## 与 AMD 面板的四个结构差异（先看这个再看 JSON）

| | 本面板（社区 12239 改） | AMD 面板（手写） |
|---|---|---|
| 格式年代 | schemaVersion **22** + `"type": "graph"`（老版）——Grafana 自动迁移兼容 | schemaVersion 39 + `timeseries`（原生） |
| 自动刷新 | **关闭**（refresh: false——手动刷新/改窗才重查） | 30s |
| 变量 | 两个（instance 节点 + gpu 编号），都从 DCGM_FI_DEV_GPU_UTIL 抽 | 一个（node） |
| 聚合面板 | 2 个 gauge（avg 温度 / sum 功耗——单值卡片范式） | 无（全折线） |

## 完整 JSON（带注释——拷贝粘贴时删掉 // 行才是合法 JSON）

```jsonc
{
 "__requires": [ // grafana.com 导出的依赖登记（与 __inputs 同族）——provisioning 加载时被忽略
  {
   "type": "panel",
   "id": "gauge",
   "name": "Gauge",
   "version": ""
  },
  {
   "type": "grafana",
   "id": "grafana",
   "name": "Grafana",
   "version": "6.7.3"
  },
  {
   "type": "panel",
   "id": "graph",
   "name": "Graph",
   "version": ""
  },
  {
   "type": "datasource",
   "id": "prometheus",
   "name": "Prometheus",
   "version": "1.0.0"
  }
 ],
 "annotations": {
  "list": [
   {
    "$$hashKey": "object:192",
    "builtIn": 1,
    "datasource": "-- Grafana --",
    "enable": true,
    "hide": true,
    "iconColor": "rgba(0, 211, 255, 1)",
    "name": "Annotations & Alerts",
    "type": "dashboard"
   }
  ]
 },
 "description": "This dashboard is to display the metrics from DCGM Exporter on a Kubernetes (1.13+) cluster",
 "editable": true,
 "gnetId": 12239, // 12239——grafana.com 的面板编号（溯源用，加载后无功能）
 "graphTooltip": 0,
 "id": null,
 "iteration": 1588401887165, // UI 编辑器留下的时间戳（无功能）
 "links": [],
 "panels": [
  {
   "aliasColors": {},
   "bars": false,
   "dashLength": 10,
   "dashes": false,
   "datasource": {
    "type": "prometheus",
    "uid": "prometheus"
   },
   "fill": 1,
   "fillGradient": 0,
   "gridPos": {
    "h": 8,
    "w": 18,
    "x": 0,
    "y": 0
   },
   "hiddenSeries": false,
   "id": 12,
   "legend": {
    "alignAsTable": true,
    "avg": true,
    "current": true,
    "max": true,
    "min": false,
    "rightSide": true,
    "show": true,
    "total": false,
    "values": true
   },
   "lines": true,
   "linewidth": 2,
   "nullPointMode": "null",
   "options": {
    "dataLinks": []
   },
   "percentage": false,
   "pointradius": 2,
   "points": false,
   "renderer": "flot",
   "seriesOverrides": [],
   "spaceLength": 10,
   "stack": false,
   "steppedLine": false,
   "targets": [  // 查询清单：一项=一条线（target 机制详见 kube-prometheus-stack.md §12.1）
    {
     "expr": "DCGM_FI_DEV_GPU_TEMP{Hostname=~\"${instance}\", gpu=~\"${gpu}\"}",
     // ★ key 辨析（实查）：序列带的 key——Hostname（DCGM 自带，被过滤）· gpu（DCGM 的
     //   GPU 编号，被过滤——单卡节点永远 "0"）· instance（Prometheus 附加的 target 标签，
     //   本查询【未用到】——它只是变量马甲名，见上文修复①）。
     //   两变量都用 =~ 正则匹配（配合 All 选项）。
     //   跨厂商注意：AMD 侧标签是 hostname（小写 h）/ gpu_id——大小写不同，抄查询易踩
     "instant": false,
     "interval": "",
     "legendFormat": "{{Hostname}} · GPU{{gpu}}",  // {{xxx}} 引用序列标签（DCGM 自带 Hostname/gpu——honorLabels 保住的归属，§5.3）
     "refId": "A"
    }
   ],
   "thresholds": [],
   "timeFrom": null,
   "timeRegions": [],
   "timeShift": null,
   "title": "GPU Temperature",  // DCGM_FI_DEV_GPU_TEMP——摄氏温度 gauge，裸指标直接画
   "tooltip": {
    "shared": true,
    "sort": 0,
    "value_type": "individual"
   },
   "type": "graph",  // ★ graph=老版折线面板类型（新版叫 timeseries）——Grafana 兼容渲染，不用改
   "xaxis": {
    "buckets": null,
    "mode": "time",
    "name": null,
    "show": true,
    "values": []
   },
   "yaxes": [
    {
     "format": "celsius",
     "label": null,
     "logBase": 1,
     "max": null,
     "min": null,
     "show": true
    },
    {
     "format": "short",
     "label": null,
     "logBase": 1,
     "max": null,
     "min": null,
     "show": true
    }
   ],
   "yaxis": {
    "align": false,
    "alignLevel": null
   }
  },
  {
   "datasource": {
    "type": "prometheus",
    "uid": "prometheus"
   },
   "gridPos": {
    "h": 8,
    "w": 6,
    "x": 18,
    "y": 0
   },
   "id": 14,
   "options": {
    "fieldOptions": {
     "calcs": [
      "mean"
     ],
     "defaults": {
      "color": {
       "mode": "thresholds"
      },
      "mappings": [],
      "max": 100,
      "min": 0,
      "thresholds": {
       "mode": "absolute",
       "steps": [
        {
         "color": "green",
         "value": null
        },
        {
         "color": "#EAB839",
         "value": 83
        },
        {
         "color": "red",
         "value": 87
        }
       ]
      },
      "unit": "celsius"
     },
     "overrides": [],
     "values": false
    },
    "orientation": "auto",
    "showThresholdLabels": false,
    "showThresholdMarkers": true
   },
   "pluginVersion": "6.7.3",
   "targets": [
    {
     "expr": "avg(DCGM_FI_DEV_GPU_TEMP{Hostname=~\"${instance}\", gpu=~\"${gpu}\"})",
     "interval": "",
     "legendFormat": "{{Hostname}} · GPU{{gpu}}",
     "refId": "A"
    }
   ],
   "timeFrom": null,
   "timeShift": null,
   "title": "GPU Avg. Temp",  // ★ gauge 单值面板 + avg() 聚合：不管选几卡，折成一个平均数指针
   "type": "gauge"
  },
  {
   "aliasColors": {},
   "bars": false,
   "dashLength": 10,
   "dashes": false,
   "datasource": {
    "type": "prometheus",
    "uid": "prometheus"
   },
   "fill": 1,
   "fillGradient": 0,
   "gridPos": {
    "h": 8,
    "w": 18,
    "x": 0,
    "y": 8
   },
   "hiddenSeries": false,
   "id": 10,
   "legend": {
    "alignAsTable": true,
    "avg": true,
    "current": true,
    "max": true,
    "min": false,
    "rightSide": true,
    "show": true,
    "total": false,
    "values": true
   },
   "lines": true,
   "linewidth": 2,
   "nullPointMode": "null",
   "options": {
    "dataLinks": []
   },
   "percentage": false,
   "pluginVersion": "6.5.2",
   "pointradius": 2,
   "points": false,
   "renderer": "flot",
   "seriesOverrides": [],
   "spaceLength": 10,
   "stack": false,
   "steppedLine": false,
   "targets": [
    {
     "expr": "DCGM_FI_DEV_POWER_USAGE{Hostname=~\"${instance}\", gpu=~\"${gpu}\"}",
     "interval": "",
     "legendFormat": "{{Hostname}} · GPU{{gpu}}",
     "refId": "A"
    }
   ],
   "thresholds": [],
   "timeFrom": null,
   "timeRegions": [],
   "timeShift": null,
   "title": "GPU Power Usage",  // 整卡功耗（瓦）
   "tooltip": {
    "shared": true,
    "sort": 0,
    "value_type": "individual"
   },
   "type": "graph",
   "xaxis": {
    "buckets": null,
    "mode": "time",
    "name": null,
    "show": true,
    "values": []
   },
   "yaxes": [
    {
     "format": "watt",
     "label": null,
     "logBase": 1,
     "max": null,
     "min": null,
     "show": true
    },
    {
     "format": "short",
     "label": null,
     "logBase": 1,
     "max": null,
     "min": null,
     "show": true
    }
   ],
   "yaxis": {
    "align": false,
    "alignLevel": null
   }
  },
  {
   "cacheTimeout": null,
   "datasource": {
    "type": "prometheus",
    "uid": "prometheus"
   },
   "gridPos": {
    "h": 8,
    "w": 6,
    "x": 18,
    "y": 8
   },
   "id": 16,
   "links": [],
   "options": {
    "fieldOptions": {
     "calcs": [
      "sum"
     ],
     "defaults": {
      "color": {
       "mode": "thresholds"
      },
      "mappings": [],
      "max": 2400,
      "min": 0,
      "nullValueMode": "connected",
      "thresholds": {
       "mode": "absolute",
       "steps": [
        {
         "color": "green",
         "value": null
        },
        {
         "color": "#EAB839",
         "value": 1800
        },
        {
         "color": "red",
         "value": 2200
        }
       ]
      },
      "unit": "watt"
     },
     "overrides": [],
     "values": false
    },
    "orientation": "horizontal",
    "showThresholdLabels": false,
    "showThresholdMarkers": true
   },
   "pluginVersion": "6.7.3",
   "targets": [
    {
     "expr": "sum(DCGM_FI_DEV_POWER_USAGE{Hostname=~\"${instance}\", gpu=~\"${gpu}\"})",
     "interval": "",
     "legendFormat": "{{Hostname}} · GPU{{gpu}}",
     "refId": "A"
    }
   ],
   "timeFrom": null,
   "timeShift": null,
   "title": "GPU Power Total",  // ★ sum() 聚合 + gauge：全部选中 GPU 的总功耗单值
   "type": "gauge"
  },
  {
   "aliasColors": {},
   "bars": false,
   "dashLength": 10,
   "dashes": false,
   "datasource": {
    "type": "prometheus",
    "uid": "prometheus"
   },
   "fill": 1,
   "fillGradient": 0,
   "gridPos": {
    "h": 8,
    "w": 12,
    "x": 0,
    "y": 16
   },
   "hiddenSeries": false,
   "id": 2,
   "interval": "",
   "legend": {
    "alignAsTable": true,
    "avg": true,
    "current": true,
    "max": true,
    "min": false,
    "rightSide": true,
    "show": true,
    "sideWidth": null,
    "total": false,
    "values": true
   },
   "lines": true,
   "linewidth": 2,
   "nullPointMode": "null",
   "options": {
    "dataLinks": []
   },
   "percentage": false,
   "pointradius": 2,
   "points": false,
   "renderer": "flot",
   "seriesOverrides": [],
   "spaceLength": 10,
   "stack": false,
   "steppedLine": false,
   "targets": [
    {
     "expr": "DCGM_FI_DEV_SM_CLOCK{Hostname=~\"${instance}\", gpu=~\"${gpu}\"} * 1000000",
     "format": "time_series",
     "interval": "",
     "intervalFactor": 1,
     "legendFormat": "{{Hostname}} · GPU{{gpu}}",
     "refId": "A"
    }
   ],
   "thresholds": [],
   "timeFrom": null,
   "timeRegions": [],
   "timeShift": null,
   "title": "GPU SM Clocks",  // ★ 表达式加工：DCGM 的时钟原始值是 MHz×10^-6 量级——* 1000000 还原成 MHz（单位陷阱，见文末）
   "tooltip": {
    "shared": true,
    "sort": 0,
    "value_type": "individual"
   },
   "type": "graph",
   "xaxis": {
    "buckets": null,
    "mode": "time",
    "name": null,
    "show": true,
    "values": []
   },
   "yaxes": [
    {
     "decimals": null,
     "format": "hertz",
     "label": "",
     "logBase": 1,
     "max": null,
     "min": null,
     "show": true
    },
    {
     "format": "short",
     "label": null,
     "logBase": 1,
     "max": null,
     "min": null,
     "show": true
    }
   ],
   "yaxis": {
    "align": false,
    "alignLevel": null
   }
  },
  {
   "aliasColors": {},
   "bars": false,
   "dashLength": 10,
   "dashes": false,
   "datasource": {
    "type": "prometheus",
    "uid": "prometheus"
   },
   "fill": 1,
   "fillGradient": 0,
   "gridPos": {
    "h": 8,
    "w": 12,
    "x": 0,
    "y": 24
   },
   "hiddenSeries": false,
   "id": 6,
   "legend": {
    "alignAsTable": true,
    "avg": true,
    "current": true,
    "max": true,
    "min": false,
    "rightSide": true,
    "show": true,
    "total": false,
    "values": true
   },
   "lines": true,
   "linewidth": 2,
   "nullPointMode": "null",
   "options": {
    "dataLinks": []
   },
   "percentage": false,
   "pointradius": 2,
   "points": false,
   "renderer": "flot",
   "seriesOverrides": [],
   "spaceLength": 10,
   "stack": false,
   "steppedLine": false,
   "targets": [
    {
     "expr": "DCGM_FI_DEV_GPU_UTIL{Hostname=~\"${instance}\", gpu=~\"${gpu}\"}",
     "interval": "",
     "legendFormat": "{{Hostname}} · GPU{{gpu}}",
     "refId": "A"
    }
   ],
   "thresholds": [],
   "timeFrom": null,
   "timeRegions": [],
   "timeShift": null,
   "title": "GPU Utilization",  // 核心 panel：GPU 计算利用率（%），排障第一站
   "tooltip": {
    "shared": true,
    "sort": 0,
    "value_type": "cumulative"
   },
   "type": "graph",
   "xaxis": {
    "buckets": null,
    "mode": "time",
    "name": null,
    "show": true,
    "values": []
   },
   "yaxes": [
    {
     "format": "percent",
     "label": null,
     "logBase": 1,
     "max": "100",
     "min": "0",
     "show": true
    },
    {
     "format": "short",
     "label": null,
     "logBase": 1,
     "max": null,
     "min": null,
     "show": true
    }
   ],
   "yaxis": {
    "align": false,
    "alignLevel": null
   }
  },
  {
   "aliasColors": {},
   "bars": false,
   "dashLength": 10,
   "dashes": false,
   "datasource": {
    "type": "prometheus",
    "uid": "prometheus"
   },
   "fill": 1,
   "fillGradient": 0,
   "gridPos": {
    "h": 8,
    "w": 12,
    "x": 0,
    "y": 32
   },
   "hiddenSeries": false,
   "id": 18,
   "legend": {
    "avg": true,
    "current": false,
    "max": true,
    "min": false,
    "rightSide": true,
    "show": true,
    "total": false,
    "values": true
   },
   "lines": true,
   "linewidth": 2,
   "nullPointMode": "null",
   "options": {
    "dataLinks": []
   },
   "percentage": false,
   "pointradius": 2,
   "points": false,
   "renderer": "flot",
   "seriesOverrides": [],
   "spaceLength": 10,
   "stack": false,
   "steppedLine": false,
   "targets": [
    {
     "expr": "DCGM_FI_DEV_FB_USED{Hostname=~\"${instance}\", gpu=~\"${gpu}\"}",
     "interval": "",
     "legendFormat": "{{Hostname}} · GPU{{gpu}}",
     "refId": "A"
    }
   ],
   "thresholds": [],
   "timeFrom": null,
   "timeRegions": [],
   "timeShift": null,
   "title": "GPU Framebuffer Mem Used",  // 显存已用（MiB）——per-GPU 一条线
   "tooltip": {
    "shared": true,
    "sort": 0,
    "value_type": "individual"
   },
   "type": "graph",
   "xaxis": {
    "buckets": null,
    "mode": "time",
    "name": null,
    "show": true,
    "values": []
   },
   "yaxes": [
    {
     "format": "decmbytes",
     "label": null,
     "logBase": 1,
     "max": null,
     "min": null,
     "show": true
    },
    {
     "format": "short",
     "label": null,
     "logBase": 1,
     "max": null,
     "min": null,
     "show": true
    }
   ],
   "yaxis": {
    "align": false,
    "alignLevel": null
   }
  },
  {
   "aliasColors": {},
   "bars": false,
   "dashLength": 10,
   "dashes": false,
   "datasource": {
    "type": "prometheus",
    "uid": "prometheus"
   },
   "fill": 1,
   "fillGradient": 0,
   "gridPos": {
    "h": 8,
    "w": 12,
    "x": 0,
    "y": 24
   },
   "hiddenSeries": false,
   "id": 4,
   "legend": {
    "alignAsTable": true,
    "avg": true,
    "current": true,
    "max": true,
    "min": false,
    "rightSide": true,
    "show": true,
    "total": false,
    "values": true
   },
   "lines": true,
   "linewidth": 2,
   "nullPointMode": "null",
   "options": {
    "dataLinks": []
   },
   "percentage": false,
   "pointradius": 2,
   "points": false,
   "renderer": "flot",
   "seriesOverrides": [],
   "spaceLength": 10,
   "stack": false,
   "steppedLine": false,
   "targets": [
    {
     "expr": "DCGM_FI_PROF_PIPE_TENSOR_ACTIVE{Hostname=~\"${instance}\", gpu=~\"${gpu}\"}",
     "interval": "",
     "legendFormat": "{{Hostname}} · GPU{{gpu}}",
     "refId": "A"
    }
   ],
   "thresholds": [],
   "timeFrom": null,
   "timeRegions": [],
   "timeShift": null,
   "title": "Tensor Core Utilization",
   "tooltip": {
    "shared": true,
    "sort": 0,
    "value_type": "cumulative"
   },
   "type": "graph",
   "xaxis": {
    "buckets": null,
    "mode": "time",
    "name": null,
    "show": true,
    "values": []
   },
   "yaxes": [
    {
     "format": "percentunit",
     "label": null,
     "logBase": 1,
     "max": "1",
     "min": "0",
     "show": true
    },
    {
     "format": "short",
     "label": null,
     "logBase": 1,
     "max": null,
     "min": null,
     "show": true
    }
   ],
   "yaxis": {
    "align": false,
    "alignLevel": null
   }
  }
 ],
 "refresh": false, // ★ 不自动刷新——只手动/改时间窗时重查（与 AMD 面板的 30s 不同）
 "schemaVersion": 22, // ★ 22=老版格式（社区面板原样）——Grafana 加载时自动迁移到内部新版，正常工作
 "style": "dark", // 老版主题字段（新版已废，无害保留）
 "tags": [],
 "templating": {
  "list": [
   {
    "allValue": ".*",
    "current": {
     "selected": true,
     "text": [
      "All"
     ],
     "value": [
      "$__all"
     ]
    },
    "datasource": {
     "type": "prometheus",
     "uid": "prometheus"
    },
    "definition": "label_values(DCGM_FI_DEV_GPU_TEMP, instance)",
    "hide": 0,
    "includeAll": true,
    "label": "节点",
    "multi": true,
    "name": "instance",  // ★ 修复①：原版 label_values(instance) 的坑——instance 是 Prometheus 抓取时
                                       //   自动附加的 target 标签（值=podIP:端口，每条被抓指标都有，AMD 侧同），
                                       //   Pod 重建 IP 就变 → 下拉选项漂移失效。改绑指标 DCGM_FI_DEV_GPU_UTIL
                                       //   抽 DCGM 自带的 Hostname 标签（恒定节点名）→ 选项稳定。
                                       //   注意名实分离：变量仍叫 instance（8 个 panel 的 ${instance} 引用不动，
                                       //   最小 diff），但抽的/过滤的都是 Hostname；instance 标签实际闲置
    "options": [],
    "query": "label_values(DCGM_FI_DEV_GPU_UTIL, Hostname)",
    "refresh": 1,
    "regex": "",
    "skipUrlSync": false,
    "sort": 0,
    "tagValuesQuery": "",
    "tags": [],
    "tagsQuery": "",
    "type": "query",
    "useTags": false
   },
   {
    "allValue": ".*",
    "current": {
     "selected": true,
     "text": [
      "All"
     ],
     "value": [
      "$__all"
     ]
    },
    "datasource": {
     "type": "prometheus",
     "uid": "prometheus"
    },
    "definition": "label_values(gpu)",
    "hide": 0,
    "includeAll": true,
    "index": -1,
    "label": "GPU 编号",
    "multi": true,
    "name": "gpu",  // ★ 修复②：同上——绑同一指标抽 gpu 标签；两个变量同探针指标（必然存在）
    "options": [],
    "query": "label_values(DCGM_FI_DEV_GPU_UTIL, gpu)",
    "refresh": 1,
    "regex": "",
    "skipUrlSync": false,
    "sort": 1,
    "tagValuesQuery": "",
    "tags": [],
    "tagsQuery": "",
    "type": "query",
    "useTags": false
   }
  ]
 },
 "time": {
  "from": "now-15m",
  "to": "now"
 },
 "timepicker": {
  "refresh_intervals": [
   "5s",
   "10s",
   "30s",
   "1m",
   "5m",
   "15m",
   "30m",
   "1h",
   "2h",
   "1d"
  ]
 },
 "timezone": "",
 "title": "NVIDIA DCGM Exporter Dashboard",
 "uid": "Oxed_c6Wz", // 社区原版带来的 uid——保持不变，删→重装才能"原位恢复"（monitoring.md §8 复现验证的基础）
 "variables": {
  "list": []
 },
 "version": 1
}
```

## 两个 gauge 面板的范式（本面板独有的教学点）

折线（graph/timeseries）答"随时间怎么变"；gauge（仪表盘）答"现在是多少"：
- `avg(DCGM_FI_DEV_GPU_TEMP{...})` → 不管选中几卡，**折成一个数**画指针
- `sum(DCGM_FI_DEV_POWER_USAGE{...})` → **加成一个总数**——"这台机器现在共耗多少瓦"
- 单值面板的 expr 必然是聚合函数（avg/sum/max）——裸指标多序列时 gauge 只取一条，
  想要确定的单值就得显式聚合

## SM Clock 的单位陷阱（DCGM 特有）

`DCGM_FI_DEV_SM_CLOCK` 原始值是 **MHz × 10⁻⁶** 量级（接近 GHz 的小数）——
expr 里 `* 1000000` 还原成 MHz。新面板抄这条查询时别把系数当噪音删掉
（AMD exporter 的 amd_gpu_clock 无此问题，原生 MHz）。

## 应用命令（原始 JSON 才是 apply 的对象）

```bash
bash monitoring/dashboards/load-dashboards.sh monitoring/dashboards monitoring
# 幂等可重跑；卸载 = kubectl delete cm nvidia-dcgm-dashboard -n monitoring
```
