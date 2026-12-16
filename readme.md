# ebid — 电力 AVC/AGC 招标公告监控

**现行实现是 `bidwatch/`。** 其余目录是它的需求、设计、参考资料,或已被取代的旧实现。

| 位置 | 是什么 | 状态 |
|---|---|---|
| [`bidwatch/`](bidwatch/) | 现行监控程序(Windows 本机 Python + Playwright)。运行、运维、故障对照、回滚见 [`bidwatch/RUNBOOK.md`](bidwatch/RUNBOOK.md) | 现行 |
| [`docs/requirements/`](docs/requirements/README.md) | 需求(01–09):做什么。编号 `FR` / `SITE` / `DATA` / `NFR` / `OPS` / `ACC` / `W` … 从该目录的 README 读起 | 现行 |
| [`docs/design/架构设计.md`](docs/design/架构设计.md) | 怎么建。§18 是落地差异,与前文冲突时以它为准 | 现行 |
| [`docs/design/实现对照.md`](docs/design/实现对照.md) | 需求里每一条现在的实现状态:已实现、部分、有意未做 | 现行 |
| [`phase2-reference/`](phase2-reference/README.md) | 二期站点的第三方参考代码:只读参考,不搬进 bidwatch | 参考 |
| `legacy/ebid-monitor/` | v2.1 容器版(Docker)。2026-11-20 起停摆,已被 bidwatch 取代;`data/ebid.db` 是旧数据迁移的来源 | 遗留 |
| `legacy/espic-linux/` | 国电投的旧方案(自动过人机验证),不再运行 | 遗留 |
| `legacy/old/` | v1、V2 方案与评审记录、已封存的 mock 测试站 | 遗留 |
| `legacy/md/`、[`docs/legacy/`](docs/legacy/) | v2.1 方案文档与早期需求稿 | 遗留,仅作历史参考 |

常用命令(在 `bidwatch/` 下执行,一律用 `bw`,不要直接敲 `python`——本机 PATH 里 `python` 先落到微软商店的占位程序,什么也不执行):

```powershell
.\bw status      # 运行状态:最近几轮、各站、待发、看门狗、计划任务
.\bw doctor      # 自检
.\bw run         # 手动加跑一轮
```

也可以双击:`status.bat`(看运行状态)、`run-round.bat`(手动加跑一轮)。
