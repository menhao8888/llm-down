# llm-down

中文 | [English](./README.md)

![Python](https://img.shields.io/badge/Python-3.10%2B-blue)
![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-green)
![Status](https://img.shields.io/badge/Status-Active-success)

llm-down 是一个面向 OpenAI 兼容接口的 LLM 可用性探测工具，适合用于模型巡检、网关验收、定时健康检查和结果归档。

- Web 控制台：在线配置、手动触发、定时任务、结果查看与下载
- CLI 批量探测：支持脚本化集成，适配自动化任务
- 本地持久化：SQLite 保存任务历史和探测结果

## 目录

- [界面预览](#界面预览)
- [功能特性](#功能特性)
- [项目结构](#项目结构)
- [环境要求](#环境要求)
- [快速开始](#快速开始)
- [配置说明](#配置说明)
- [CLI 用法](#cli-用法)
- [输出说明](#输出说明)
- [打包 EXE（Windows）](#打包-exewindows)
- [开源协作](#开源协作)
- [安全说明](#安全说明)
- [Roadmap](#roadmap)
- [License](#license)

## 界面预览

![控制台首页](images/Snipaste_2026-03-10_18-25-40.png)
![任务与结果视图](images/Snipaste_2026-03-10_18-25-27.png)

## 功能特性

- 支持 `chat` / `responses` / `embeddings` 三种探测方式
- 支持手动模型列表与自动模型发现（从服务端拉取）
- 支持并发、超时、重试等核心参数调优
- 支持分钟级定时调度与历史结果追踪
- 支持 JSON / CSV 导出，便于二次分析与归档

## 项目结构

```text
.
├─ llm_probe_web.py         # Web 服务入口（调度器 + API）
├─ llm_model_probe.py       # CLI 探测入口
├─ llm_probe_webui/         # 前端静态资源
├─ llm_probe_config.json    # 运行时配置（缺失时自动生成）
├─ llm_probe_data.sqlite3   # 运行时数据库（启动后生成）
├─ build_exe.ps1            # Windows PowerShell 打包脚本
└─ llm-probe.spec           # PyInstaller 打包配置
```

## 环境要求

- Python 3.10 及以上
- Windows / Linux / macOS
- 可访问目标 LLM 网关（OpenAI 兼容 API）

## 快速开始

### 1) 配置 API Key（推荐环境变量）

```powershell
$env:OPENAI_API_KEY = "your_api_key"
```

### 2) 启动 Web 控制台

```powershell
python .\llm_probe_web.py --host 0.0.0.0 --port 8008
```

### 3) 打开浏览器

```text
http://127.0.0.1:8008/
```

## 配置说明

程序会在运行目录读取 `llm_probe_config.json`，不存在时自动生成默认配置。

```json
{
  "base_url": "http://127.0.0.1:3000",
  "api_key": "",
  "api_key_env": "OPENAI_API_KEY",
  "methods": ["chat", "responses", "embeddings"],
  "models": "",
  "concurrency": 32,
  "timeout_s": 10,
  "retries": 1,
  "schedule_enabled": true,
  "schedule_every_min": 10
}
```

关键字段：

- `api_key`：直接填写密钥，不建议提交到仓库
- `api_key_env`：密钥环境变量名，推荐 `OPENAI_API_KEY`
- `models`：空字符串表示自动拉取；非空时按逗号分隔模型名
- `schedule_enabled` / `schedule_every_min`：控制定时任务

## CLI 用法

```powershell
python .\llm_model_probe.py `
  --base-url "http://127.0.0.1:3000" `
  --api-key-env OPENAI_API_KEY `
  --methods "chat,responses,embeddings" `
  -j 16 `
  --timeout 25 `
  --retries 1 `
  --out ".\probe_result"
```

常用参数：

- `--models "gpt-4o-mini,text-embedding-3-large"`：手动指定模型列表
- `--models-file .\models.txt`：从文件读取模型（每行一个）
- `--out`：输出前缀，自动生成 `.json` 与 `.csv`

## 输出说明

- Web 控制台可查看任务统计、单模型明细并下载结果
- CLI 默认输出：
  - `xxx.json`：完整任务元数据与结果
  - `xxx.csv`：扁平化结果，便于表格分析

## 打包 EXE（Windows）

```powershell
.\build_exe.ps1
```

默认输出：

```text
dist\llm-probe.exe
```

## 开源协作

欢迎通过 GitHub Issue / Pull Request 参与共建：

1. Fork 本仓库
2. 创建功能分支（`feat/xxx`）
3. 提交变更并附上必要说明
4. 发起 Pull Request

建议提交前自查：

- 不提交真实 API Key 或敏感配置
- 变更附带复现步骤或使用示例
- 文档与代码同步更新

## 安全说明

- 请优先使用环境变量提供 API Key，避免硬编码到配置文件
- 建议将本地运行产生的数据库、日志和临时结果加入 `.gitignore`
- 若误提交密钥，请立即轮换并清理历史

## Roadmap

- 增加更多接口兼容策略与探测模板
- 增加聚合报表与趋势视图
- 提供容器化部署方案
- 完善测试与 CI 工作流

## License

本项目采用 MIT License，详见 [LICENSE](./LICENSE)。
