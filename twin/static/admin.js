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


  const ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

  function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, ch => ESCAPES[ch]);
  }

  // X 长文的 Markdown 来自外部站点，先整体转义再拼标签，链接只放行 http(s)，
  // 这样即使原文带 <script> 或 javascript: 也只会变成纯文本。
  function inline(value) {
    return value
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
      .replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (match, alt, url) => (
        /^https?:\/\//i.test(url) ? `<img src="${url}" alt="${alt}" loading="lazy">` : alt))
      .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (match, label, url) => (
        /^https?:\/\//i.test(url)
          ? `<a href="${url}" target="_blank" rel="noreferrer noopener">${label}</a>`
          : label));
  }

  function markdown(text) {
    const lines = escapeHtml(text).replace(/\r\n?/g, '\n').split('\n');
    const out = [];
    let paragraph = [];
    let list = '';
    let code = null;

    const flushParagraph = () => {
      if (paragraph.length) out.push(`<p>${inline(paragraph.join(' '))}</p>`);
      paragraph = [];
    };
    const closeList = () => {
      if (list) out.push(`</${list}>`);
      list = '';
    };
    const beginBlock = () => { flushParagraph(); closeList(); };
    const openList = kind => {
      if (list === kind) return;
      closeList();
      out.push(`<${kind}>`);
      list = kind;
    };

    for (const line of lines) {
      if (/^\s*```/.test(line)) {
        if (code === null) { beginBlock(); code = []; } else { out.push(`<pre><code>${code.join('\n')}</code></pre>`); code = null; }
        continue;
      }
      if (code !== null) { code.push(line); continue; }
      if (!line.trim()) { beginBlock(); continue; }
      const heading = /^(#{1,6})\s+(.*)$/.exec(line);
      if (heading) {
        beginBlock();
        const level = Math.min(6, heading[1].length + 1);
        out.push(`<h${level}>${inline(heading[2])}</h${level}>`);
        continue;
      }
      const quote = /^&gt;\s?(.*)$/.exec(line);
      if (quote) { beginBlock(); out.push(`<blockquote>${inline(quote[1])}</blockquote>`); continue; }
      const bullet = /^\s*[-*]\s+(.*)$/.exec(line);
      if (bullet) { flushParagraph(); openList('ul'); out.push(`<li>${inline(bullet[1])}</li>`); continue; }
      const ordered = /^\s*\d+\.\s+(.*)$/.exec(line);
      if (ordered) { flushParagraph(); openList('ol'); out.push(`<li>${inline(ordered[1])}</li>`); continue; }
      paragraph.push(line.trim());
    }
    if (code !== null) out.push(`<pre><code>${code.join('\n')}</code></pre>`);
    flushParagraph();
    closeList();
    return out.join('\n');
  }

  function isMarkdown(text) {
    return /^\s*#{1,6}\s+\S/m.test(String(text || '')) || /!\[[^\]]*\]\(https?:/i.test(String(text || ''));
  }

  function markdownFragment(container, text) {
    container.innerHTML = markdown(text);
    container.querySelectorAll('img').forEach(image => {
      image.addEventListener('error', () => {
        const link = document.createElement('a');
        link.href = image.src;
        link.target = '_blank';
        link.rel = 'noreferrer noopener';
        link.className = 'image-error';
        link.textContent = `图片加载失败：${image.alt || image.src}`;
        image.replaceWith(link);
      });
    });
    return container;
  }

  global.Admin = { node, formatTime, request, requestJSON, requestText, requestAny,
    escapeHtml, markdown, isMarkdown, markdownFragment };
})(typeof globalThis === 'undefined' ? window : globalThis);
