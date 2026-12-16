# 二期站点参考素材(phase2-reference)

> 建于 2026-12-10。来源:pengzechen/Bidding 克隆(`C:\work\github\Bidding`,HEAD `9e5874c`,见 `_provenance.txt`)。
> **用途**:二期三个站(华能 chng、电能e招采 espic、国能e购 neep)解锁时的实现参考,统一存放便于管理,不必再翻完整克隆。
> **许可证警告**:上游仓库无 LICENSE(默认保留所有权利)——只读参考、抄接口地图与思路,**不得把代码搬进 bidwatch**。本目录已纳入 git 跟踪(2026-12-10 用户确认仓库为私有;若仓库将来转公开,须先把本目录连同其 git 历史一并移除)。

## 各文件说明

| 文件 | 站点 | 状态与价值 | 解锁条件(D-18) |
|---|---|---|---|
| `chng.py` | 华能集团 ec.chng.com.cn | 公开 API 地图的完整实现:`/scm-uiaoauth-web/s/business/uiaouth/queryAnnouncementByTitle` + `announcementDetail`,11 个分类码;「瑞数 stealth」= playwright-stealth + 页内同源 fetch | 按此地图实测公开通道,过 D-08 登录决策门 |
| `espic.py` | 电能e招采 ebid.espic.com.cn | **半成品(上游自标「待校验」)**:列表 URL 与我方一致(`bulletinListNew.html?dates=300&...`),详情页形态/SSR-or-AJAX 未确认 | 搜索段 bug 修复 + 留运行记录(SITE-15);雷池滑块仍只有 OS 级真实鼠标路线(见 `C:\work\ebid\legacy\espic-linux\`) |
| `neep.py` | 国家能源e购 neep.shop | JSON 接口取询价/竞谈/采购结果三类——**与 03 §9「无公开列表」结论相反的反证** | 复核接口是否公开可用,结论回写 03 |
| `cnnc.py` | 中核集团 one.cnncecp.com(暂不在接入计划) | 瑞数 persistent context 绕过 + 滑块验证码流程 + PDF 正文提取,仅作反爬手法参考 | 无(非计划内站点) |
| `captcha.py` | (配合 cnnc) | **OpenCV 模板匹配解 Anji-plus 图片滑块**——⚠️ 只适用于 Anji-plus 类,**对雷池行为分析滑块无效**(2026-12-10 确认,勿再误用于 espic) | 无 |

## 相关材料位置

- 一期参考与设计:`C:\work\ebid\docs\design\架构设计.md` §15(二期预留)
- 站点事实: `C:\work\ebid\docs\requirements\03-站点清单与适配需求.md` §8/§9
- espic 自研资产(滑块配方): `C:\work\ebid\legacy\espic-linux\patrol.mjs` + 记忆 `ebid-minimal-state`
- BidMonitor-AI 克隆中 espic 的标题选择器:`a:has(.z-tender-title)`(`script_links.py:18`),已记录在需求文档,克隆本身以一期模块完成后删除

## 清理时机

一期 5 适配器完成 + 二期三站各按解锁条件处理完毕后,本文件夹与两个上游克隆可一并删除。
