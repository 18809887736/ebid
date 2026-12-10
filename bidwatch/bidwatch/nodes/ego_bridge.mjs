// ego 桥脚本(A6,设计稿 §4.1)——由 `ego-browser nodejs -e "await import('<本文件>')"` 执行。
// 输入(环境变量):BW_TASK、BW_KEYWORDS(竖线分隔)、BW_PAGES
// 输出:stdout 逐行 NDJSON —— {"type":"row","kw":"AVC","row":{...}} / {"type":"done","ok":true|false,"error":"..."}
// 日志一律走 stderr,不污染 stdout。P1 实现(通道依据 2026-10-30 实测:host_cdt_rpa.ps1 同法)。
