/* 管理后台共享前端工具。
 *
 * 新增管理页时引用本文件，并从 Admin 取用这些函数；不要在页面里再写一套。
 * 协议约定：非 2xx 一律抛出 Error，消息优先取响应体里的 detail，缺失时用 `HTTP <status>`。
 * 例外只有聊天的 SSE 流与附件上传（chat.html），它们不走 JSON 约定。
 */
(function (global) {
  'use strict';

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function formatTime(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '—';
    return date.toLocaleString('zh-CN', {
      year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
    });
  }

  async function errorMessage(response) {
    let detail = `HTTP ${response.status}`;
    try {
      const payload = await response.json();
      if (payload && typeof payload.detail === 'string') detail = payload.detail;
    } catch (error) {
      /* 非 JSON 错误页保持 HTTP 状态码，不把解析错误当成失败原因 */
    }
    return detail;
  }

  async function request(path, options) {
    const response = await fetch(path, { ...(options || {}), cache: 'no-store' });
    if (!response.ok) throw new Error(await errorMessage(response));
    return response;
  }

  function requestJSON(path, options) {
    return request(path, options).then(response => response.json());
  }

  function requestText(path, options) {
    return request(path, options).then(response => response.text());
  }

  async function requestAny(path, options) {
    const response = await request(path, options);
    const type = response.headers.get('content-type') || '';
    return type.includes('application/json') ? response.json() : response.text();
  }

  global.Admin = { node, formatTime, request, requestJSON, requestText, requestAny };
})(typeof globalThis === 'undefined' ? window : globalThis);
