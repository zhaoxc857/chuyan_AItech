// Rust 在 about:blank 窗口注入此函数。失败可能先于加载页或 DOMContentLoaded 到达。
function _renderStartup(failure) {
  if (window.__CS_LOADING_ERROR__ || window.__CS_LOADING_CLOSING__) return;
  if (failure) window.__CS_LOADING_ERROR__ = true;

  function mount() {
    if (window.__CS_LOADING_CLOSING__ || (!failure && window.__CS_LOADING_ERROR__)) return;
    if (!document.getElementById('cs-title')) {
      const style = document.createElement('style');
      style.textContent =
        'html,body{margin:0;min-height:100vh}' +
        'body{background:#EDF0F6;color:#131A26;font:15px/1.6 system-ui,sans-serif;display:flex}' +
        '.wrap{margin:auto;width:440px;max-width:calc(100% - 48px);padding:18px 0}' +
        'h1{margin:0 0 8px;font-size:18px;font-weight:600}' +
        '#cs-hint{margin:0 0 14px;white-space:pre-line;overflow-wrap:anywhere;color:#4B586D}' +
        '.failed #cs-hint{font-size:13px;overflow:auto;max-height:25vh}' +
        '#cs-bar{height:4px;background:#E3E9F2;border-radius:2px;overflow:hidden}' +
        '#cs-bar span{display:block;width:40%;height:100%;background:#2C4E92;border-radius:2px;animation:cs-slide 1.2s ease-in-out infinite}' +
        '@keyframes cs-slide{0%{transform:translateX(-100%)}100%{transform:translateX(250%)}}' +
        '@media (prefers-reduced-motion:reduce){#cs-bar span{animation:none;width:100%}}' +
        'textarea{display:block;width:100%;box-sizing:border-box;resize:none;font:14px/1.55 system-ui,sans-serif;color:inherit;background:#FFF;border:1px solid #A4B3C9;border-radius:6px;padding:8px 12px}' +
        '#cs-status{margin:6px 0 0;font-size:13px}' +
        'button{margin:14px 12px 0 0;padding:7px 18px;font:inherit;font-size:14px;color:inherit;background:#FFF;border:1px solid #68748A;border-radius:6px;cursor:pointer}' +
        'button:hover{background:#E3E9F2}' +
        'button:disabled{opacity:.6;cursor:not-allowed}' +
        ':focus-visible{outline:2px solid #2C4E92;outline-offset:2px}' +
        '@media (prefers-color-scheme:dark){' +
        'body{background:#131A26;color:#EDF0F6}' +
        '#cs-hint{color:#C2CFE1}#cs-bar{background:#2A3444}#cs-bar span{background:#7FA0E8}' +
        'button,textarea{background:#1B2432;color:#EDF0F6;border-color:#8A94A6}' +
        'button:hover{background:#26303F}:focus-visible{outline-color:#7FA0E8}}' +
        '#cs-copy{background:#2C4E92;color:white;border-color:transparent}' +
        '#cs-copy:hover{background:#213D75}';
      (document.head || document.documentElement).appendChild(style);
      document.body.innerHTML =
        '<main class="wrap"><h1 id="cs-title" role="status">正在启动本地服务…</h1>' +
        '<p id="cs-hint">首次启动会准备本地数据库和练习题目，可能需要一两分钟。请保持窗口打开。</p>' +
        '<div id="cs-bar"><span></span></div>' +
        '<section id="cs-diagnostic" hidden>' +
        '<textarea id="cs-summary" rows="5" aria-label="可分享的排查摘要" readonly spellcheck="false"></textarea>' +
        '<p id="cs-status" role="status">只复制上框中的摘要，不含本机路径或原始日志。</p>' +
        '</section>' +
        '<button id="cs-copy" type="button" hidden>复制排查摘要</button>' +
        '<button id="cs-cancel" type="button">取消启动</button></main>';
      document.getElementById('cs-cancel').addEventListener('click', async () => {
        try { await window.__TAURI__.core.invoke('cancel_startup'); }
        catch { window.close(); }
      });
    }
    if (!failure) return;
    document.body.classList.add('failed');
    document.getElementById('cs-title').textContent = '本地服务启动失败';
    document.getElementById('cs-hint').textContent = failure.localMessage;
    document.getElementById('cs-bar').hidden = true;
    document.getElementById('cs-cancel').textContent = '退出';
    document.getElementById('cs-diagnostic').hidden = false;
    const field = document.getElementById('cs-summary');
    const status = document.getElementById('cs-status');
    const copy = document.getElementById('cs-copy');
    const summary = failure.summary;
    field.value = summary;
    copy.hidden = false;
    copy.addEventListener('click', async () => {
      try {
        // 单独复制 Rust 生成的固定摘要，永远不读取本机详情或当前页面选区。
        await navigator.clipboard.writeText(summary);
        status.textContent = '已复制排查摘要，不含本机路径或原始日志。';
      } catch {
        // about:blank 可能没有剪贴板权限。保留可见的只读选区供系统快捷键使用。
        field.value = summary;
        field.focus();
        field.select();
        status.textContent = '已选中排查摘要，请按 Ctrl+C 复制。';
      }
    });
  }
  if (document.readyState === 'loading' || !document.body) {
    document.addEventListener('DOMContentLoaded', mount, { once: true });
  } else {
    mount();
  }
}
