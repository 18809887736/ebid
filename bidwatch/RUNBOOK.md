# RUNBOOK — bidwatch 运维手册(OPS-08)

> **在这台机器的命令行里不要直接敲 `python`**:PATH 里微软商店的占位程序(`WindowsApps\python.exe`)排在 miniconda 之前,
> 直接敲 `python -m bidwatch …` 什么也不会执行,看起来像成功了却没有效果(此前 `auth set` 两次没有生效,很可能是这个原因)。
> 本手册的命令一律写成 `bw <子命令>`,即 `bidwatch\bw.bat`(在 `bidwatch` 目录下执行);它会用 bidwatch 实际所在的解释器。
> 双击也可以:`status.bat` 看运行状态,`run-round.bat` 手动加跑一轮。

> 2026-12-12 · 配套 docs/design/架构设计.md §11/§14 与 docs/design/实现对照.md;所有命令在 `C:\work\ebid\bidwatch\` 下执行。

## 1. 日常命令

| 场景 | 命令 |
|---|---|
| 手动加跑一轮(全站) | `bw run` |
| 单站补查 | `bw run --site chnenergy` |
| 查历史公告 | `bw history --kw AVC --days 7` |
| 看灰度站的命中 | `bw history --status gray` |
| 导出 CSV | `bw history --days 30 --export runtime\export.csv` |
| 词库预演(改词前) | `bw vocab`(对最近 7 天**扫描到的全部公告**按 config 里的词库重新判定,含未命中的);
| 临时试几个词、不动配置 | `bw vocab --include "AVC,储能" --exclude "研究"`(还可加 `--batch`、`--days`、`--show` |
| 看运行状态 | `bw status`(最近几轮、各站与停止原因、待发、看门狗、计划任务的下次运行时间) |
| 看最近的日志 | `bw log --lines 80` |
| 自检 | `bw doctor` |
| 暂时停掉监控 | `bw stop`(禁用全部计划任务,巡检和看门狗都停;这是有意停机) |
| 恢复监控 | `bw start`(`bw restart` 是先停再启) |

日常巡检由任务计划自动执行(ebid-round-0830 / ebid-round-1430),看门狗每小时第 7 分运行一次(ebid-watchdog,由 24 个每日触发器组成)。看门狗每次运行写一条心跳;巡检轮次、日报和 `doctor` 都会核对它,超过 3 小时没有心跳就提醒——看门狗自己停了也能被发现。

## 2. 上线/变更流程

首次部署用一条命令带着走,三步都过才算可以开启通知:

```powershell
bw setup            # 第 1 步自检 → 第 2 步凭据加一封真实测试邮件 → 第 3 步跑一轮验证;任何一步失败都会停下并说明下一步
bw setup --no-mail  # 演练模式:第 2 步只检查凭据是否已存,不真实发信(改完代码后拿它当完整回归也行)
```

需要手动做的几件事:

```powershell
bw install-tasks --apply  # 注册 3 个计划任务,并当场复核(--remove 卸载)
bw auth set smtp_primary --code-file runtime\qq_code.txt
#   文件里一行账号、一行 SMTP 授权码;读取并校验成功后自动删除这个明文文件(推荐,不经终端输入)
bw auth status            # 看凭据是否已存
bw mail-test              # 两个已配置渠道各发一封真实测试邮件
```

当前的邮件通道:SMTP(QQ)是主通道;agently 是备援(已 OAuth 授权)。备援报 auth 错误(令牌过期)时重新 `agently-cli auth login`,把授权链接发给用户点击。
发件人显示名由 `notify.sender_name` 配置(现为「bidwatch 监控」)。

改词库/改站点开关:直接编辑 `config.yaml`,下一轮生效(FR-23);改词前建议 `bw vocab` 预演。
升级代码后:`bw doctor`、`bw selftest --site <站> --live`、再跑一轮 `bw run`(Playwright 升级见第 5 节)。

## 3. 状态判读

- `mail_status`: idle(本轮无可发内容)/ sent(已配置渠道全部成功)/ partial(部分成功,缺口自动补发)/ dual_fail(全失败:spool 落盘+toast+退出码 3;若启用了 agently 备援,未送达公告已先行发出)/ sent_via_fallback(主通道失败、备援已送达:公告与日报都已发出,不落盘、不改退出码,但每天提醒一次去修主通道)/ no_channels(通知已开启却没有可用邮件通道:按邮件故障处理,退出码 3 加桌面提醒)/ skipped(通知关闭)。
- 站点 status:`ok` 正常;`empty` 真空窗(0 条属正常,不计失败——只用于没有设下限、或请求都正常且确实没有新公告的站点);`blocked` 疑似被站点的防护或验证页拦住;`error` 请求或解析报错;`partial` 部分失败可能漏采。
- `partial`(日报里带 ⚠,不算失败):部分类目取数请求失败;或到达页数上限、而已取到的最旧公告仍晚于窗口起点(可能漏采)。
  `status` 会列出每个类目的停止原因(翻完 / 增量停止 / 页数上限 / 请求失败)。
- 站点告警:同一站连续 2 轮 `blocked`/`error` 后发一封站点告警邮件(同一站 24 小时至多一封),恢复时发一封恢复通知。
- pending 积压:邮件通道恢复后下一轮自动补发;>24h 看门狗会 toast。
- 正文未获取:站点没有可读正文时(国网),标题只含批次穿透词的公告照常通知,「命中」一栏写作「某某词|正文未获取」。
  这是按「宁重勿漏」故意放行的可能相关公告;嫌多可把 `keywords.notify_when_body_unreadable` 改为 false。
- 截止变更:同一公告的截止时间变了(新值非空且与库里不同)时,已通知的公告回到待发并标注「截止变更」;
  没取到截止时间不算变化。

## 4. 故障对照

| 现象 | 处置 |
|---|---|
| 没收到日报/新标邮件 | 查 `mail_status`(runs 表或日志);agently 报 auth → 重新 `agently-cli auth login`;SMTP 报 auth → 授权码重生成+`auth set` |
| 任务没跑 | `doctor` 看任务计划段;`Start-ScheduledTask ebid-round-0830` 手动点燃;确认机器唤醒(StartWhenAvailable 补跑) |
| 日报或邮件里出现「看门狗已 N 小时没有运行」,或 `doctor` 的「看门狗心跳」为 FAIL | `bw install-tasks --apply` 重新注册(会当场复核三个任务);确认任务计划服务在运行 |
| 某站连续 error/blocked | `history`/日志看该站;blocked=反爬升级,人工浏览器确认站点是否改版 |
| pending 积压 toast | 修邮件通道;恢复后下一轮自动补发 |
| 磁盘 toast | 清理 C 盘(<2GB 告警);备份在 `runtime/backup/` 可删旧的 |

## 5. 依赖升级（Playwright，RR-11）

Playwright 版本固定在 `pyproject.toml`（当前 1.64.1），浏览器构建与它绑定。升级步骤：

1. 改 `pyproject.toml` 里的版本号，执行 `pip install -e bidwatch` 与 `python -m playwright install chromium`。
2. 跑单测 `python -m pytest tests/unit -q`，再跑真站标定：`bw selftest --site chdtp --live` 与 `--site sgcc --live`（这两个站依赖浏览器过防护）。
3. 任一步失败就回退版本号并重装；通过后再观察一轮灰度站的采集结果。

## 6. 备份与恢复

- 每日首轮自动 `VACUUM INTO runtime/backup/bidwatch-YYYYMMDD.db`,保留 14 份。
- 恢复:停轮次(锁自然释放)→ 用备份覆盖 `runtime/bidwatch.db` → `doctor` 验证。

## 7. 新站点上线(灰度)

站点接入流程见 `docs/requirements/03` §10。配置里打开一个新站时同时加 `gray: true`:

```yaml
  sgcc_etp:   { name: "国网电工交易专区", enabled: true, gray: true, url: "https://sgccetp.com.cn/" }
```

- 灰度期间该站的命中只记录为 `gray` 状态,不进待发队列、不发信;日报里仍能看到它的扫描数和命中数。
- 查看灰度命中:`bw history --status gray --site <站点代号>`;用 `vocab` 预演词库效果。
- 观察至少 3 天(覆盖一次空窗和一次故障)后,把 `gray` 改成 `false`(或删掉)即转正:之后的新命中正常发信;灰度期间已记录的命中不补发。

## 8. 回滚(OPS-09)

每个可用版本都打了标签(`git tag` 查看)。回滚就是把工作区切回那个标签:

1. 用 `bw status` 确认最近一轮已经结束(没有正在跑的轮次)。
2. `cd C:\work\ebid && git status`(先看有没有未提交的改动),然后 `git switch --detach <标签>`。
3. `cd bidwatch && python -m pytest tests/unit -q`,再 `bw doctor`,最后手动跑一轮 `bw run`。
4. 要回到最新版本:`git switch main`。

数据库向前兼容:新版本多出来的表,旧版本会忽略;回滚后这些表仍在,重新升级时接着用。

## 9. 已知限制(诚实清单)

- cdt-ec 门户、华能=真实浏览器(ego)节点;国能e购=逐核心词查询(每轮约 20 次请求);agently 令牌过期需重新 auth login;
- 当前八个站点全部正常通知(国能E招、犀维、华电、国网、大唐门户;国能e购、华能、电工专区于 2026-12-15 灰度转正)。灰度期间记下的命中不补发,用 `bw history --status gray` 查看。
- 华电静态列表只含最新 ~10-30 条,补漏深翻不可用(SITE-12/SITE-14 等 SITE 项见 docs/requirements/03);
- FR-42 增量停止为页级粒度(整页已见即停),日期倒序站点语义安全;
- 灰度观察期:2026-12-11 起 3 天(至 12-14),期间已实测两轮全 ok + 邮件送达。2026-12-15 复盘(生产库):电工专区 15 轮(14 ok、1 真空窗)、华能 14 轮全 ok、国能e购 15 轮全 ok 且 19 条命中全部是真实 AVC/AGC/一次调频类公告。
- 机器睡过某个槽位时,任务计划醒来后补跑;补跑的那一轮记在槽位所属的那一天(v0.3.0 起),不会占用当天的槽位。被睡眠、关机或超时终止的轮次,下一轮开始时会记为失败(原因「进程中断」),`bw status` 不会一直显示「运行中」。
