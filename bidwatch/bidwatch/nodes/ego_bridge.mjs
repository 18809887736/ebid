// ego 桥脚本(A6,设计稿 §4.1)——由 `ego-browser nodejs -e "await import('<本文件>')"` 执行。
// ego 的 nodejs 环境注入 taskSpace 全局:页面用 task.page("p1") 获取(host_cdt_rpa.mjs:58 同法);
// console.log 被 ego 重定向到日志流,因此 NDJSON 两条流(stdout/stderr)都要扫(nodes/ego.py)。
// 输入:全局 __BW = {task, keywords, pages}(由 nodes/ego.py 写进执行代码串;环境变量 BW_* 仅作兜底)
// 输出:NDJSON —— {"type":"row","page":1,"kw":"AVC","row":{...}} / {"type":"done","ok":true|false,"error":"..."}
// 日志一律 console.error,带 [ego-bridge] 前缀,不与 NDJSON 混淆。
// 只读采集红线(SITE-G3):只打开公开列表页、只发列表/查询请求,不点任何报名/投标按钮。

const CDT_URL = "https://www.cdt-ec.com/notice/moreController/toMore?globleType=0";
const CDT_API = "/notice/moreController/getList";
// 华能(W08,2026-12-11 实测):本机无头浏览器过不了防护,ego 真实浏览器可加载;
// 列表接口公开,返回的每行自带 announcementHtml(正文),不需要另取详情。
const CHNG_HOME = "https://ec.chng.com.cn/channel/home/#/";
const CHNG_API = "/scm-uiaoauth-web/s/business/uiaouth/queryAnnouncementByTitle";
const CHNG_DETAIL = "/scm-uiaoauth-web/s/business/uiaouth/announcementDetail";
const CHNG_PAGE = 20;

function emit(obj) { console.log(JSON.stringify(obj)); }
function slog(...a) { console.error("[ego-bridge]", ...a); }
function fail(msg) { emit({ type: "done", ok: false, error: msg }); }

// 参数经全局 __BW 传入(nodes/ego.py build_code);ego 的脚本环境不反映后续调用传入的环境变量,
// env 仅作兼容兜底。
const cfg = (typeof __BW !== "undefined" && __BW) ? __BW : {
  task: process.env.BW_TASK || "",
  keywords: (process.env.BW_KEYWORDS || "").split("|").filter(Boolean),
  pages: parseInt(process.env.BW_PAGES || "1", 10) || 1,
};
const bwTask = String(cfg.task || "");
const keywords = Array.isArray(cfg.keywords)
  ? cfg.keywords.map(String).filter(Boolean)
  : String(cfg.keywords || "").split("|").filter(Boolean);
const pages = parseInt(cfg.pages, 10) || 1;
const hasEgo = typeof taskSpace !== "undefined" && taskSpace !== null;

function stripHtml(html) {
  if (!html) return "";
  return String(html)
    .replace(/<(script|style)\b[\s\S]*?<\/\1>/gi, " ")
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;/g, " ").replace(/&amp;/g, "&").replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'")
    .replace(/\s+/g, " ")
    .trim();
}

async function withSpace(name, body) {
  const day = new Date().toISOString().slice(0, 10);
  const space = await taskSpace(`${name}-${day}`);
  try {
    await body(space.page("p1"));
  } finally {
    try { await space.finish({ keep: [] }); }   // 关任务空间,不留窗口(cdt_rpa.mjs:129 同法)
    catch (e) { slog("space.finish 失败:", e && e.message); }
  }
}

async function cdtPortal() {
  await withSpace("bw-cdt-portal", async (page) => {
    slog(`打开 cdt-ec: ${CDT_URL}`);
    await page.goto(CDT_URL, { timeout: 60000 });
    await page.waitForLoadState("load", { timeout: 60000 }).catch(() => {});

    // 页内查询:成功返回行数组;页面还在过防护或会话未建立时返回 null(不抛出)
    async function query(kw, p) {
      const body = `page=${p}&limit=10&messagetype=0&startDate=&endDate=` +
        `&message_title=${encodeURIComponent(kw)}&purchase_unit=&purchase_unit_agent=` +
        `&purchase_code=&purchase_type=&message_no=&pro_bidding_mothod=`;
      try {
        const res = await page.fetch(CDT_API, {
          method: "POST",
          headers: { "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                     "x-requested-with": "XMLHttpRequest" },
          body,
          timeout: 20000,
        });
        const parsed = JSON.parse(res.body || "{}");
        return Array.isArray(parsed.data) ? parsed.data : null;
      } catch (e) {
        return null;
      }
    }

    // 确定性等待(FR-15):不再固定等 5 秒,而是拿第一个关键词每秒探一次,直到查询能正常返回为止,最多约 20 秒
    let ready = false;
    for (let attempt = 0; attempt < 20; attempt++) {
      const rows = await query(keywords[0], 1);
      if (rows !== null) {
        ready = true;
        if (attempt > 0) slog(`页内查询在第 ${attempt + 1} 次探测时就绪`);
        break;
      }
      await page.waitForTimeout(1000);
    }
    if (!ready) {
      fail("cdt-ec 页内查询 20 秒内未能正常返回(疑似未过防护)");
      return;
    }

    for (const kw of keywords) {
      for (let p = 1; p <= pages; p++) {
        const rows = await query(kw, p);
        if (rows === null) {
          fail(`查询失败 ${kw}(第 ${p} 页)`);
          return;
        }
        slog(`关键词=${kw} 第${p}页 返回 ${rows.length} 条`);
        for (const row of rows) emit({ type: "row", page: p, kw, row });
        await page.waitForTimeout(2000);   // 礼貌间隔(01 §3)
      }
    }
    emit({ type: "done", ok: true, error: null });
  });
}

async function chng() {
  await withSpace("bw-chng", async (page) => {
    slog(`打开华能: ${CHNG_HOME}`);
    await page.goto(CHNG_HOME, { timeout: 60000 });
    let ready = false;
    for (let i = 0; i < 10; i++) {   // 防护挑战后页面才出内容:文字长度 > 200 视为就绪,最多等 30 秒
      await page.waitForTimeout(3000);
      const n = await page.evaluate(() => document.body ? document.body.innerText.length : 0);
      if (n > 200) { ready = true; break; }
    }
    if (!ready) {
      fail("华能首页 30 秒内未加载出内容(疑似未过防护)");
      return;
    }
    const all = [];
    for (let p = 1; p <= pages; p++) {
      const res = await page.evaluate(async ([url, body]) => {
        try {
          const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
                                       body: JSON.stringify(body) });
          return [r.status, await r.text()];
        } catch (e) { return [-1, "ERR " + e.message]; }
      }, [CHNG_API, { type: "103", start: (p - 1) * CHNG_PAGE, limit: CHNG_PAGE }]);
      const [status, text] = res;
      if (status !== 200) {
        fail(`华能列表接口 HTTP ${status}`);
        return;
      }
      let parsed;
      try { parsed = JSON.parse(text); } catch (e) { fail("华能列表接口返回非 JSON"); return; }
      const rows = (parsed && parsed.root) || [];
      slog(`华能 第${p}页 返回 ${rows.length} 条 / 总数 ${parsed && parsed.totalCount}`);
      for (const row of rows) {
        all.push({ type: "row", page: p, kw: "", row: {
          announcementId: row.announcementId,
          announcementTitle: row.announcementTitle,
          createtime: row.createtime,
          companyName: row.companyName,
          tenderNo: row.tenderNo,
          businessInfo: row.businessInfo,
          announcementUrl: row.announcementUrl,
        } });
      }
      if (rows.length < CHNG_PAGE) break;   // 翻完
      await page.waitForTimeout(2000);   // 礼貌间隔(01 §3)
    }
    // 列表行的正文字段是空的:标题含「批次穿透词」的公告另取详情(每轮只有少数几条),正文随行带回
    const pen = Array.isArray(cfg.pen) ? cfg.pen.map(String).filter(Boolean) : [];
    const maxDetail = parseInt(cfg.max_detail, 10) || 15;
    let detailed = 0;
    for (const msg of all) {
      if (detailed >= maxDetail || pen.length === 0) break;
      const title = String(msg.row.announcementTitle || "");
      if (!pen.some((w) => title.includes(w))) continue;
      const res = await page.evaluate(async (url) => {
        try {
          const r = await fetch(url);
          const j = await r.json();
          return [r.status, (j && j.data && j.data.announcement && j.data.announcement.announcementHtml) || ""];
        } catch (e) { return [-1, ""]; }
      }, `${CHNG_DETAIL}?announcementId=${msg.row.announcementId}`);
      if (res[0] === 200 && res[1]) msg.row.text = stripHtml(res[1]).slice(0, 20000);
      detailed += 1;
      await page.waitForTimeout(2000);
    }
    slog(`华能 批次穿透详情 ${detailed} 条`);
    for (const msg of all) emit(msg);
    emit({ type: "done", ok: true, error: null });
  });
}

if (!hasEgo) {
  fail("ego 未注入 taskSpace 全局(nodejs -e 环境异常)");
} else {
  const run = bwTask === "cdt_portal" ? cdtPortal : (bwTask === "chng" ? chng : null);
  if (!run) {
    fail(`未知任务: ${bwTask}`);
  } else if (bwTask === "cdt_portal" && keywords.length === 0) {
    fail("无关键词(BW_KEYWORDS 为空)");
  } else {
    run().catch((e) => {
      slog("桥异常:", e && (e.stack || e.message));
      fail(String((e && e.message) || e));
    });
  }
}
