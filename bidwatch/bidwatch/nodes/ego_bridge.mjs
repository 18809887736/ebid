// ego 桥脚本(A6,设计稿 §4.1)——由 `ego-browser nodejs -e "await import('<本文件>')"` 执行。
// 输入(环境变量):BW_TASK(cdt_portal)、BW_KEYWORDS(竖线分隔)、BW_PAGES(每词页数)
// 输出:stdout 逐行 NDJSON —— {"type":"row","kw":"AVC","row":{...原始字段...}} / {"type":"done","ok":true|false,"error":"..."}
// 日志一律走 stderr,不污染 stdout。
// 通道依据:2026-10-30 实测(host_cdt_rpa.ps1 同法)——ego 真实浏览器打开 cdt-ec 过瑞数后,
// 页面上下文内直接 POST /notice/moreController/getList 可取真数据(layui 表格控件显示与否无关)。
// 只读采集红线(SITE-G3):仅 goto 公开列表页与页内查询 POST,不点任何报名/投标按钮。

const CDT_URL = "https://www.cdt-ec.com/notice/moreController/toMore?globleType=0";
const API = "/notice/moreController/getList";

function emit(obj) { console.log(JSON.stringify(obj)); }
function slog(...a) { console.error("[ego-bridge]", ...a); }

const task = process.env.BW_TASK || "";
const keywords = (process.env.BW_KEYWORDS || "").split("|").filter(Boolean);
const pages = parseInt(process.env.BW_PAGES || "1", 10) || 1;

if (task !== "cdt_portal") {
  emit({ type: "done", ok: false, error: `未知任务: ${task}` });
} else if (keywords.length === 0) {
  emit({ type: "done", ok: false, error: "无关键词(BW_KEYWORDS 为空)" });
}

async function main() {
  slog(`打开 cdt-ec: ${CDT_URL}`);
  await page.goto(CDT_URL, { timeout: 60000 });
  await page.waitForLoadState("load", { timeout: 60000 }).catch(() => {});
  await page.waitForTimeout(5000);   // 瑞数挑战完成后页面稳定(实测节奏)

  let anyRows = false;
  for (const kw of keywords) {
    for (let p = 1; p <= pages; p++) {
      const body = `page=${p}&limit=10&messagetype=0&startDate=&endDate=` +
        `&message_title=${encodeURIComponent(kw)}&purchase_unit=&purchase_unit_agent=` +
        `&purchase_code=&purchase_type=&message_no=&pro_bidding_mothod=`;
      try {
        const res = await page.fetch(API, {
          method: "POST",
          headers: { "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                     "x-requested-with": "XMLHttpRequest" },
          body,
          timeout: 20000,
        });
        const rows = JSON.parse(res.body || "{}").data || [];
        slog(`关键词=${kw} 第${p}页 返回 ${rows.length} 条`);
        for (const row of rows) emit({ type: "row", kw, row });
        if (rows.length > 0) anyRows = true;
      } catch (e) {
        slog(`关键词=${kw} 第${p}页 查询失败: ${e && e.message}`);
        emit({ type: "done", ok: false, error: `查询失败 ${kw}: ${e && e.message}` });
        return;
      }
      await page.waitForTimeout(2000);   // 礼貌间隔(01 §3)
    }
  }
  emit({ type: "done", ok: true, error: null, rows_any: anyRows });
}

main().catch((e) => {
  slog("桥异常:", e && (e.stack || e.message));
  emit({ type: "done", ok: false, error: String((e && e.message) || e) });
});
