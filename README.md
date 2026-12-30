# 工作日志 · 手账本 astrbot_plugin_worklog

> 工具调用记录 SQLite 永久存证 + LivingMemory 记忆库互通 + 手账风管理面板 + 可配置记录提示词
> 版本：1.2.0 ｜ 作者：夕小柠

## 这是什么

把 AI 每次工具调用（做了什么、传了什么参数、结果如何）**永久**记进 SQLite，翻旧账一字不落：

- 工具调用自动记录，永久保存，不做任何自动清理 / 衰减
- 写入时同步进 LivingMemory 记忆库（importance=0.7），对话时可检索
- 手账风 WUI 面板：搜索、日期过滤、统计、删除、手动写入
- 可配置记录提示词：工具调用时自动注入，引导 AI 记录修改内容

## 快速上手

1. 安装后进 WUI 面板：`/api/v1/plugins/extensions/astrbot_plugin_worklog/worklog`
2. 默认 `auto_record` 开启 + `summary_prompt` 已配置，工具调用后 AI 会自动判断并记录
3. 想手动记：在面板里直接写一条

## 配置项

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| summary_prompt | 内置 | 工具调用时注入的记录提示词，可自由修改，留空关闭注入 |
| auto_record | 开启 | 自动记录开关，AI 在工具调用后按提示词自动判断并记录 |

## 模型工具（LLM 可直接调用）

- `worklog_add`：记录工作内容（支持 summary 总结）
- `worklog_search`：检索历史工作记录
- `worklog_delete`：按 id 删除记录（需 confirm=true 确认，防止误删）

## WUI 面板功能

- 手账风日记列表，支持搜索、日期过滤、统计、删除
- 手动写入工作日志记录
- 面板路径：`/api/v1/plugins/extensions/astrbot_plugin_worklog/worklog`

## 数据存储

- SQLite 数据库 `worklog.db`，表结构含工具名、参数、结果、状态、耗时、会话、平台等字段，永久保留。

## 互通

- 写入日志时同步进 LivingMemory 记忆库（importance=0.7），AI 对话时可检索到历史工作记录。
- 旧路径兼容：`/api/v1/plugins/extensions/astrbot_plugin_bridge/worklog` 仍可用。

## 文件结构

```
main.py        # 插件主逻辑：注入、API、模型工具
worklog_db.py  # SQLite 持久化存储
```

## 版本记录

- 1.2.0：新增 worklog_delete 模型工具，AI 可自主按 id 删除记录（带确认开关）
- 1.1.0：从 bridge 拆分独立，LivingMemory 互通 + 面板齐备

## 联系

- 插件群：720440381
